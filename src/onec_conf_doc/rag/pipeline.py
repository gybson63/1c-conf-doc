"""End-to-end indexing and RAG pipeline."""

from __future__ import annotations

import hashlib
import logging
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from onec_conf_doc.config import AppConfig, EmbeddingsConfig
from onec_conf_doc.export_detect import detect_export_configuration, validate_expected_configuration
from onec_conf_doc.export_slot import slot_has_export, validate_slot_name
from onec_conf_doc.markdown.generator import write_markdown
from onec_conf_doc.parser.scanner import scan_export
from onec_conf_doc.parser.type_registry import (
    blank_to_none,
    resolve_object_type,
    resolve_optional_object_type,
)
from onec_conf_doc.parser.xml_parser import parse_metadata_file
from onec_conf_doc.progress import iter_progress, use_progress
from onec_conf_doc.rag.chunker import chunk_file
from onec_conf_doc.rag.embedding_cache import EmbeddingCache
from onec_conf_doc.rag.embeddings import create_embedding_provider
from onec_conf_doc.rag.embeddings.base import (
    EmbeddingProvider,
    EmbeddingUnavailableError,
    embedding_unavailable_error,
)
from onec_conf_doc.rag.faiss_index import FaissIndex, SearchResult
from onec_conf_doc.rag.llm import LLMProvider, create_llm_provider
from onec_conf_doc.rag.role_search import search_roles_by_object, split_metadata_object_name
from onec_conf_doc.rag.search_ranking import (
    apply_name_match_boost,
    hit_score,
    object_type_matches,
    object_type_rank,
    query_match_strength,
)
from onec_conf_doc.storage.sqlite import SQLiteIndexer, StoredConfiguration

logger = logging.getLogger("onec_conf_doc")

VECTORS_MISSING_MESSAGE = (
    "Search vectors are missing. Run conf-doc index without --skip-embeddings "
    "or conf-doc embed to build the FAISS index."
)


class VectorsMissingError(RuntimeError):
    """Semantic search cannot run because the FAISS index has no vectors."""

    def __init__(self) -> None:
        super().__init__(VECTORS_MISSING_MESSAGE)


class MetadataObjectNotFoundError(LookupError):
    """Requested metadata object is not in the indexed configuration."""

    def __init__(self, configuration_name: str, object_name: str) -> None:
        self.configuration_name = configuration_name
        self.object_name = object_name
        super().__init__(f"Object not found: {configuration_name} / {object_name}")


@dataclass
class DeleteConfigurationResult:
    name: str
    objects_count: int
    docs_removed: bool
    vectors_removed: bool
    export_removed: bool = False


@dataclass
class IndexStats:
    configuration_name: str = ""
    configuration_synonym: str = ""
    objects_total: int = 0
    objects_updated: int = 0
    objects_skipped: int = 0
    objects_deleted: int = 0
    chunks_total: int = 0
    chunks_rebuilt: int = 0
    embeddings_cached: int = 0
    embeddings_computed: int = 0


class Pipeline:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.indexer = SQLiteIndexer(config.db_path)
        self.indexer.init_schema()
        self._embedding_cache = EmbeddingCache(self.indexer)
        self._embedding_providers: dict[str, EmbeddingProvider] = {}
        self._faiss: FaissIndex | None = None
        self._llm: LLMProvider | None = None

    def resolve_active_configuration(self, configuration: str | None = None) -> StoredConfiguration:
        """Resolve a request override, the configured default, or the only indexed entry."""
        name = configuration or self.config.configuration
        if name:
            cfg = self.indexer.resolve_configuration(name)
            if cfg is None:
                from onec_conf_doc.config_names import configuration_not_found_message

                candidates = [c.name for c in self.indexer.list_configurations()]
                raise ValueError(configuration_not_found_message(name, candidates))
            return cfg
        configs = self.indexer.list_configurations()
        if not configs:
            msg = "No configurations indexed. Run conf-doc index first."
            raise ValueError(msg)
        if len(configs) > 1:
            names = ", ".join(c.name for c in configs)
            msg = (
                f"Multiple configurations in database ({names}). "
                "Specify 'configuration' in the request or set a default in config.yaml."
            )
            raise ValueError(msg)
        return configs[0]

    @property
    def active_configuration(self) -> StoredConfiguration:
        return self.resolve_active_configuration()

    def embeddings_config_for(self, configuration_name: str) -> EmbeddingsConfig:
        return self.config.embeddings_for(configuration_name)

    def embedding_provider_for(self, configuration_name: str) -> EmbeddingProvider:
        if configuration_name not in self._embedding_providers:
            self._embedding_providers[configuration_name] = create_embedding_provider(
                self.embeddings_config_for(configuration_name)
            )
        return self._embedding_providers[configuration_name]

    @property
    def embedding_provider(self) -> EmbeddingProvider:
        return self.embedding_provider_for(self.active_configuration.name)

    def reset_embedding_provider(self, configuration_name: str | None = None) -> None:
        """Drop cached embedding provider(s) and FAISS handle after config change."""
        if configuration_name is None:
            self._embedding_providers.clear()
        else:
            self._embedding_providers.pop(configuration_name, None)
        self._faiss = None

    def faiss_index_for(self, configuration_name: str) -> FaissIndex:
        return FaissIndex(
            self.config.vectors_dir_for(configuration_name),
            self.config.faiss,
            self.embedding_provider_for(configuration_name).dimension,
        )

    @property
    def faiss_index(self) -> FaissIndex:
        cfg = self.active_configuration
        if self._faiss is None:
            self._faiss = self.faiss_index_for(cfg.name)
            self._faiss.load()
        return self._faiss

    @property
    def llm(self) -> LLMProvider:
        if self._llm is None:
            self._llm = create_llm_provider(self.config.llm)
        return self._llm

    def delete_configuration(
        self,
        name: str,
        *,
        remove_files: bool = True,
        progress_callback: Callable[[str], None] | None = None,
    ) -> DeleteConfigurationResult:
        def report(msg: str) -> None:
            logger.info(msg)
            if progress_callback is not None:
                progress_callback(msg)

        cfg = self.indexer.resolve_configuration(name)
        if cfg is None:
            return self._delete_export_slot_only(
                name,
                remove_files=remove_files,
                progress_callback=progress_callback,
            )

        slot_name = validate_slot_name(cfg.name)
        docs_dir = self.config.docs_dir_for(slot_name)
        vectors_dir = self.config.vectors_dir_for(slot_name)
        export_dir = self.config.export_dir_for(slot_name)
        objects_count = cfg.objects_count

        report(f"Удаление конфигурации «{cfg.name}» (объектов: {objects_count})")
        self.indexer.delete_configuration(cfg.id, progress=report)
        report("Запись удалена из SQLite")

        docs_removed = False
        vectors_removed = False
        export_removed = False
        if remove_files:
            report(f"Удаление markdown: {docs_dir}")
            docs_removed = _remove_tree_inside(docs_dir, self.config.output / "docs")
            if docs_removed:
                report("Markdown удалён")
            else:
                report("Markdown не найден на диске")

            report(f"Удаление FAISS: {vectors_dir}")
            vectors_removed = _remove_tree_inside(vectors_dir, self.config.output / "vectors")
            if vectors_removed:
                report("FAISS удалён")
            else:
                report("FAISS не найден на диске")

            report(f"Удаление выгрузки: {export_dir}")
            export_removed = _remove_tree_inside(export_dir, self.config.exports_dir())
            if export_removed:
                report("Выгрузка удалена")
            else:
                report("Папка выгрузки не найдена на диске")
        else:
            report("Файлы на диске сохранены (remove_files=false)")

        self._faiss = None

        report(f"Конфигурация «{cfg.name}» удалена")

        return DeleteConfigurationResult(
            name=cfg.name,
            objects_count=objects_count,
            docs_removed=docs_removed,
            vectors_removed=vectors_removed,
            export_removed=export_removed,
        )

    def _delete_export_slot_only(
        self,
        name: str,
        *,
        remove_files: bool = True,
        progress_callback: Callable[[str], None] | None = None,
    ) -> DeleteConfigurationResult:
        def report(msg: str) -> None:
            logger.info(msg)
            if progress_callback is not None:
                progress_callback(msg)

        name = validate_slot_name(name)
        export_dir = self.config.export_dir_for(name)
        docs_dir = self.config.docs_dir_for(name)
        vectors_dir = self.config.vectors_dir_for(name)
        if not export_dir.is_dir() and not docs_dir.is_dir() and not vectors_dir.is_dir():
            from onec_conf_doc.config_names import configuration_not_found_message

            candidates = [c.name for c in self.indexer.list_configurations()]
            raise ValueError(configuration_not_found_message(name, candidates))

        report(f"Удаление слота «{name}» (записи в базе нет)")
        docs_removed = False
        vectors_removed = False
        export_removed = False
        if remove_files:
            if docs_dir.is_dir():
                report(f"Удаление markdown: {docs_dir}")
                docs_removed = _remove_tree_inside(docs_dir, self.config.output / "docs")
            if vectors_dir.is_dir():
                report(f"Удаление FAISS: {vectors_dir}")
                vectors_removed = _remove_tree_inside(vectors_dir, self.config.output / "vectors")
            if export_dir.is_dir():
                report(f"Удаление выгрузки: {export_dir}")
                export_removed = _remove_tree_inside(export_dir, self.config.exports_dir())
                if export_removed:
                    report("Слот выгрузки удалён")
        report(f"Слот «{name}» удалён")
        return DeleteConfigurationResult(
            name=name,
            objects_count=0,
            docs_removed=docs_removed,
            vectors_removed=vectors_removed,
            export_removed=export_removed,
        )

    def index_export(
        self,
        *,
        source: Path | None = None,
        expected_configuration: str | None = None,
        skip_embeddings: bool = False,
        force: bool = False,
        show_progress: bool | None = None,
        progress_callback: Callable[[str], None] | None = None,
    ) -> IndexStats:
        progress = use_progress(show_progress) if progress_callback is None else False
        export_source = source or self.config.source
        stats = IndexStats()

        config_info = detect_export_configuration(export_source)
        validate_expected_configuration(config_info, expected_configuration)
        # Explicit source (CLI --source, API path) is indexed as given.
        # Canonical slot is used when the caller did not pass a path.
        if source is None and slot_has_export(self.config, config_info.name):
            from onec_conf_doc.export_slot import slot_export_root

            export_root = slot_export_root(self.config, config_info.name)
            config_info.export_path = str(export_root.resolve())
        if progress_callback:
            progress_callback(
                f"Конфигурация в папке: {config_info.name}"
                + (f" ({config_info.synonym})" if config_info.synonym else "")
            )

        config_id = self.indexer.upsert_configuration(config_info)
        stats.configuration_name = config_info.name
        stats.configuration_synonym = config_info.synonym

        docs_dir = self.config.docs_dir_for(config_info.name)
        run_id = self.indexer.start_index_run(config_id)
        export_root = Path(config_info.export_path)

        refs = scan_export(export_root)
        total_refs = len(refs)
        updated_object_ids: list[int] = []
        parse_bar = iter_progress(
            refs,
            total=total_refs,
            desc="Объекты",
            unit="obj",
            disable=not progress,
        )
        for ref in parse_bar:
            stats.objects_total += 1
            existing_hash = self.indexer.get_object_hash(config_id, ref.object_type, ref.name)
            obj = parse_metadata_file(
                ref.path,
                ref.object_type,
                source_root=export_root,
                name=ref.name if ref.object_type == "Subsystem" else None,
            )

            if existing_hash == obj.content_hash:
                stats.objects_skipped += 1
            else:
                md_path = write_markdown(
                    obj,
                    docs_dir,
                    configuration_name=config_info.name,
                    configuration_synonym=config_info.synonym,
                )
                object_id = self.indexer.upsert_object(config_id, obj, md_path)
                updated_object_ids.append(object_id)
                stats.objects_updated += 1

            if progress_callback and (
                stats.objects_total == 1
                or stats.objects_total == total_refs
                or stats.objects_total % 100 == 0
            ):
                progress_callback(
                    f"Обработано {stats.objects_total}/{total_refs} объектов "
                    f"(обновлено {stats.objects_updated}, пропущено {stats.objects_skipped})"
                )

            set_postfix = getattr(parse_bar, "set_postfix", None)
            if set_postfix is not None:
                set_postfix(
                    updated=stats.objects_updated,
                    skipped=stats.objects_skipped,
                    refresh=False,
                )

        scanned_keys = {(ref.object_type, ref.name) for ref in refs}
        deleted_ids = self.indexer.delete_objects_not_in_scan(config_id, scanned_keys)
        stats.objects_deleted = len(deleted_ids)

        chunking_hash = self._chunking_hash()
        stored_chunking = self.indexer.get_configuration_chunking_hash(config_id)
        chunking_changed = bool(stored_chunking) and stored_chunking != chunking_hash
        chunk_full = force or chunking_changed

        if chunk_full or updated_object_ids or deleted_ids:
            if chunk_full:
                stats.chunks_rebuilt = self._build_chunks_incremental(
                    config_id,
                    updated_object_ids,
                    show_progress=progress,
                    full=True,
                )
            else:
                stats.chunks_rebuilt = self._build_chunks_incremental(
                    config_id,
                    updated_object_ids,
                    show_progress=progress,
                    full=False,
                )
        stats.chunks_total = self.indexer.count_chunks_for_config(config_id)
        self.indexer.set_configuration_chunking_hash(config_id, chunking_hash)

        embed_force = force
        emb_cfg = self.embeddings_config_for(config_info.name)
        if not skip_embeddings and not embed_force:
            faiss_probe = self.faiss_index_for(config_info.name)
            if faiss_probe.map_path.exists() and faiss_probe.load():
                stored_model = faiss_probe.stored_model
                if stored_model is None or stored_model != emb_cfg.model:
                    embed_force = True
            elif faiss_probe.index_path.exists():
                embed_force = True

        if not skip_embeddings:
            embed_total = self.build_embeddings(
                config_id,
                config_info.name,
                show_progress=progress,
                force=embed_force,
                stats=stats,
                progress_callback=progress_callback,
            )
            if embed_total:
                stats.chunks_total = embed_total

        self.indexer.finish_index_run(run_id, stats.objects_total, stats.chunks_total)
        return stats

    def _build_chunks_incremental(
        self,
        config_id: int,
        object_ids: list[int],
        *,
        show_progress: bool = False,
        full: bool = False,
    ) -> int:
        max_tokens = self.config.chunking.max_tokens
        overlap = self.config.chunking.overlap_tokens

        if full:
            self.indexer.clear_chunks(config_id)
            targets = self.indexer.get_all_objects_with_md(config_id)
        else:
            id_set = set(object_ids)
            targets = [
                row for row in self.indexer.get_all_objects_with_md(config_id) if row[0] in id_set
            ]

        chunk_bar = iter_progress(
            targets,
            total=len(targets),
            desc="Чанки",
            unit="obj",
            disable=not show_progress,
        )
        for object_id, _object_type, _name, md_path in chunk_bar:
            path = Path(md_path)
            if not path.exists():
                continue
            if not full:
                self.indexer.delete_chunks_for_object(object_id)
            chunks = chunk_file(path, max_tokens=max_tokens, overlap_tokens=overlap)
            payload = [
                (idx, text, str(path), tokens, content_hash)
                for idx, text, tokens, content_hash in chunks
            ]
            self.indexer.insert_chunks(object_id, payload)

        return len(targets)

    @staticmethod
    def _compute_chunking_hash(max_tokens: int, overlap_tokens: int) -> str:
        from onec_conf_doc.rag.chunker import CHUNKER_VERSION

        payload = f"{CHUNKER_VERSION}:{max_tokens}:{overlap_tokens}".encode()
        return hashlib.sha256(payload).hexdigest()

    def _chunking_hash(self) -> str:
        return self._compute_chunking_hash(
            self.config.chunking.max_tokens,
            self.config.chunking.overlap_tokens,
        )

    def build_embeddings(
        self,
        config_id: int | None = None,
        configuration_name: str | None = None,
        *,
        show_progress: bool = False,
        force: bool = False,
        stats: IndexStats | None = None,
        progress_callback: Callable[[str], None] | None = None,
    ) -> int:
        if config_id is None or configuration_name is None:
            cfg = self.active_configuration
            config_id = cfg.id
            configuration_name = cfg.name

        chunks = self.indexer.get_chunks_for_embedding(config_id)
        faiss_idx = self.faiss_index_for(configuration_name)
        emb_cfg = self.embeddings_config_for(configuration_name)
        provider = self.embedding_provider_for(configuration_name)
        model = emb_cfg.model
        dimension = provider.dimension
        built_at = datetime.now(UTC).isoformat()

        if not chunks:
            self.indexer.clear_chunk_vector_ids(config_id)
            empty = np.array([], dtype=np.float32).reshape(0, dimension)
            faiss_idx.build(empty, [])
            faiss_idx.save(model=model, built_at=built_at)
            if stats is not None:
                stats.embeddings_cached = 0
                stats.embeddings_computed = 0
            return 0

        cache = self._embedding_cache
        miss_indices: list[int] = []
        vectors_by_index: list[np.ndarray | None] = [None] * len(chunks)
        cached_count = 0

        if not force:
            cached_map = cache.get_many(
                config_id,
                [content_hash for _cid, _text, content_hash in chunks],
                model,
            )
            for i, (_cid, _text, content_hash) in enumerate(chunks):
                cached = cached_map.get(content_hash)
                if cached is not None:
                    vectors_by_index[i] = cached
                    cached_count += 1
                else:
                    miss_indices.append(i)
        else:
            miss_indices = list(range(len(chunks)))

        if progress_callback:
            progress_callback(
                f"Эмбеддинги: {len(chunks)} чанков, в кэше {cached_count}, "
                f"к API {len(miss_indices)}"
            )

        if miss_indices:
            batch_size = emb_cfg.batch_size
            miss_texts = [chunks[i][1] for i in miss_indices]
            computed_vectors: list[list[float]] = []
            batch_count = (len(miss_texts) + batch_size - 1) // batch_size
            embed_bar = iter_progress(
                range(0, len(miss_texts), batch_size),
                total=batch_count,
                desc="Эмбеддинги",
                unit="batch",
                disable=not show_progress,
            )
            for batch_no, start in enumerate(embed_bar, start=1):
                batch = miss_texts[start : start + batch_size]
                computed_vectors.extend(provider.embed_documents(batch))
                if progress_callback and (
                    batch_no == 1 or batch_no == batch_count or batch_no % 10 == 0
                ):
                    done = min(batch_no * batch_size, len(miss_texts))
                    progress_callback(
                        f"Эмбеддинги: {done}/{len(miss_texts)} чанков "
                        f"(батч {batch_no}/{batch_count})"
                    )

            cache_items: list[tuple[str, np.ndarray]] = []
            for j, chunk_index in enumerate(miss_indices):
                vector = np.array(computed_vectors[j], dtype=np.float32)
                vectors_by_index[chunk_index] = vector
                cache_items.append((chunks[chunk_index][2], vector))
            cache.put_batch(config_id, model, dimension, cache_items)

        chunk_ids = [cid for cid, _text, _hash in chunks]
        filled_vectors = [v for v in vectors_by_index if v is not None]
        vectors = np.vstack(filled_vectors).astype(np.float32)

        faiss_idx.dimension = dimension
        faiss_idx.build(vectors, chunk_ids)
        faiss_idx.save(model=model, built_at=built_at)

        if show_progress:
            from tqdm import tqdm

            tqdm.write(f"FAISS: сохранено {len(chunk_ids)} векторов", file=sys.stderr)

        mapping = {chunk_id: i for i, chunk_id in enumerate(chunk_ids)}
        self.indexer.clear_chunk_vector_ids(config_id)
        self.indexer.update_chunk_vector_ids(mapping)
        self._faiss = None

        computed_count = len(miss_indices)
        if stats is not None:
            stats.embeddings_cached = cached_count
            stats.embeddings_computed = computed_count
        return len(chunk_ids)

    def embedding_status(self) -> str | None:
        """Return a user-facing hint when embeddings/FAISS are missing or stale."""
        cfg = self.active_configuration
        chunks = self.indexer.get_chunks_for_embedding(cfg.id)
        if not chunks:
            return "Нет чанков в базе. Выполните: conf-doc index"

        faiss_idx = self.faiss_index_for(cfg.name)
        index_path = faiss_idx.index_path
        legacy_path = self.config.output / "vectors" / "index.faiss"

        if not index_path.exists():
            if legacy_path.exists():
                return (
                    "Индекс векторов в старом расположении (output/vectors/). "
                    "После переиндексации нужно пересобрать эмбеддинги: conf-doc embed"
                )
            return f"Индекс векторов не найден ({index_path}). Выполните: conf-doc embed"

        if not faiss_idx.load():
            return f"Не удалось загрузить индекс ({index_path}). Выполните: conf-doc embed"

        expected_model = self.embeddings_config_for(cfg.name).model
        if faiss_idx.stored_model is None:
            return (
                "Индекс векторов без метаданных модели (устаревший формат). "
                "Выполните: conf-doc embed"
            )
        if faiss_idx.stored_model != expected_model:
            return (
                f"Модель эмбеддингов в индексе ({faiss_idx.stored_model}) "
                f"не совпадает с конфигом ({expected_model}). Выполните: conf-doc embed"
            )

        uncached = self._embedding_cache.count_uncached_chunks(cfg.id, expected_model)
        if uncached:
            return (
                f"Эмбеддинги не актуальны ({uncached} чанков без кэша). Выполните: conf-doc embed"
            )

        db_chunk_ids = {cid for cid, _text, _hash in chunks}
        mapped_ids = set(faiss_idx._vector_to_chunk.values())
        if not mapped_ids & db_chunk_ids:
            return (
                "Индекс векторов не соответствует чанкам в базе (устарел после index). "
                "Выполните: conf-doc embed"
            )
        return None

    def rebuild_embeddings(
        self,
        *,
        show_progress: bool | None = None,
        force: bool = False,
        stats: IndexStats | None = None,
    ) -> int:
        progress = use_progress(show_progress)
        cfg = self.active_configuration
        return self.build_embeddings(
            cfg.id,
            cfg.name,
            show_progress=progress,
            force=force,
            stats=stats,
        )

    def search_roles_by_object(
        self,
        object_name: str,
        *,
        configuration: StoredConfiguration | None = None,
        rights: str | None = None,
        metadata_type: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, object]]:
        cfg = configuration or self.active_configuration
        requested_name = object_name.strip()
        prefix, short_name = split_metadata_object_name(requested_name)
        canonical_prefix = resolve_object_type(prefix) if prefix else None
        canonical_metadata_type = resolve_optional_object_type(metadata_type)
        if not self._metadata_object_exists(
            cfg.id,
            short_name,
            object_type=canonical_prefix,
        ):
            raise MetadataObjectNotFoundError(cfg.name, requested_name)
        role_chunks = self.indexer.get_role_chunks_for_search(cfg.id)
        return search_roles_by_object(
            role_chunks,
            object_name=requested_name,
            rights=blank_to_none(rights),
            metadata_type=canonical_metadata_type,
            limit=limit,
        )

    def _metadata_object_exists(
        self,
        config_id: int,
        name: str,
        *,
        object_type: str | None,
    ) -> bool:
        wanted = name.strip().casefold()
        if not wanted:
            return False
        for row in self.indexer.find_objects_by_exact_name(config_id, name):
            if str(row["name"]).casefold() != wanted:
                continue
            if object_type is None or object_type_matches(row.get("object_type", ""), object_type):
                return True
        return False

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        configuration: StoredConfiguration | None = None,
        object_type: str | None = None,
    ) -> list[dict[str, object]]:
        cfg = configuration or self.active_configuration
        requested_type = resolve_optional_object_type(object_type) or ""
        try:
            return self._semantic_search(
                query,
                top_k=top_k,
                cfg=cfg,
                requested_type=requested_type,
            )
        except EmbeddingUnavailableError as exc:
            logger.warning("Embedding search unavailable: %s", exc)
            hits = self._lexical_only_hits(query, cfg.id, requested_type, top_k=top_k)
            if hits:
                return hits
            raise
        except VectorsMissingError:
            hits = self._lexical_only_hits(query, cfg.id, requested_type, top_k=top_k)
            if hits:
                return hits
            raise

    def _provider_for_search(self, configuration_name: str) -> EmbeddingProvider:
        try:
            provider = self.embedding_provider_for(configuration_name)
            _ = provider.dimension
        except EmbeddingUnavailableError:
            raise
        except Exception as exc:
            raise embedding_unavailable_error(exc) from exc
        return _SearchEmbeddingProvider(provider)

    def _semantic_search(
        self,
        query: str,
        *,
        top_k: int,
        cfg: StoredConfiguration,
        requested_type: str,
    ) -> list[dict[str, object]]:
        provider = self._provider_for_search(cfg.name)
        faiss_idx = FaissIndex(
            self.config.vectors_dir_for(cfg.name),
            self.config.faiss,
            provider.dimension,
        )
        faiss_idx.load()
        fetch_k = max(top_k * 8, top_k)
        ntotal = faiss_idx.ntotal
        if ntotal == 0:
            raise VectorsMissingError()

        while True:
            results = faiss_idx.search(provider, query, top_k=fetch_k)
            hits = [self._result_to_dict(r) for r in results]
            hits = [h for h in hits if h.get("name")]
            lexical = self._lexical_name_hits(query, cfg.id)
            if requested_type:
                hits = [
                    h for h in hits if object_type_matches(h.get("object_type", ""), requested_type)
                ]
                lexical = [
                    h
                    for h in lexical
                    if object_type_matches(h.get("object_type", ""), requested_type)
                ]
            hits = apply_name_match_boost(hits, query, lexical)
            if not requested_type:
                deduped = self._dedupe_hits(hits, top_k=top_k * 3)
                return self._rank_hits(deduped, top_k=top_k)

            unique_objects = {(h.get("object_type"), h.get("name")) for h in hits}
            exhausted = ntotal == 0 or fetch_k >= ntotal
            if len(unique_objects) >= top_k or exhausted:
                deduped = self._dedupe_hits(hits, top_k=max(len(hits), top_k))
                return self._rank_hits(deduped, top_k=top_k)
            fetch_k = min(ntotal, max(fetch_k * 2, fetch_k + 1))

    def _lexical_only_hits(
        self,
        query: str,
        config_id: int,
        requested_type: str,
        *,
        top_k: int,
    ) -> list[dict[str, object]]:
        lexical = self._lexical_name_hits(query, config_id)
        if requested_type:
            lexical = [
                h for h in lexical if object_type_matches(h.get("object_type", ""), requested_type)
            ]
        if not lexical:
            return []
        hits = apply_name_match_boost([], query, lexical)
        if not requested_type:
            deduped = self._dedupe_hits(hits, top_k=top_k * 3)
            return self._rank_hits(deduped, top_k=top_k)
        deduped = self._dedupe_hits(hits, top_k=max(len(hits), top_k))
        return self._rank_hits(deduped, top_k=top_k)

    def _lexical_name_hits(self, query: str, config_id: int) -> list[dict[str, object]]:
        objects = self.indexer.find_objects_by_exact_name(config_id, query)
        hits: list[dict[str, object]] = []
        for obj in objects:
            strength = query_match_strength(query, str(obj["name"]), str(obj.get("synonym") or ""))
            if strength <= 0:
                continue
            chunk = self.indexer.get_preferred_chunk(int(str(obj["id"])))
            if chunk is None:
                continue
            hits.append(
                {
                    "chunk_id": chunk["id"],
                    "score": 0.0,
                    "text": chunk.get("text", ""),
                    "object_type": chunk.get("object_type", ""),
                    "name": chunk.get("name", ""),
                    "synonym": chunk.get("synonym", ""),
                    "configuration_name": chunk.get("configuration_name", ""),
                    "configuration_synonym": chunk.get("configuration_synonym", ""),
                    "md_path": chunk.get("md_path", ""),
                    "chunk_index": chunk.get("chunk_index", 0),
                    "_match_strength": strength,
                }
            )
        hits.sort(key=lambda h: object_type_rank(str(h.get("object_type", ""))))
        return hits

    @staticmethod
    def _rank_hits(hits: list[dict[str, object]], *, top_k: int) -> list[dict[str, object]]:
        return sorted(
            hits,
            key=lambda h: (
                -hit_score(h),
                object_type_rank(str(h.get("object_type", ""))),
            ),
        )[:top_k]

    @staticmethod
    def _dedupe_hits(hits: list[dict[str, object]], *, top_k: int) -> list[dict[str, object]]:
        best: dict[tuple[object, object], dict[str, object]] = {}
        for hit in hits:
            key = (hit.get("object_type"), hit.get("name"))
            text = str(hit.get("text", ""))
            score = hit_score(hit)
            has_help = "## Справка" in text or "предназначен" in text.lower()
            prev = best.get(key)
            if prev is None:
                best[key] = hit
                continue
            prev_score = hit_score(prev)
            prev_text = str(prev.get("text", ""))
            prev_has_help = "## Справка" in prev_text or "предназначен" in prev_text.lower()
            prefer_help = has_help and not prev_has_help and score >= prev_score - 0.05
            if score > prev_score + 0.02 or prefer_help:
                best[key] = hit
        ranked = sorted(best.values(), key=lambda h: hit_score(h), reverse=True)
        return ranked[:top_k]

    def query_rag(
        self,
        question: str,
        *,
        top_k: int = 5,
        configuration: StoredConfiguration | None = None,
    ) -> dict[str, object]:
        hits = self.search(question, top_k=top_k, configuration=configuration)
        context_parts: list[str] = []
        for hit in hits:
            text = str(hit.get("text", ""))
            obj_type = hit.get("object_type", "")
            name = hit.get("name", "")
            config_name = hit.get("configuration_name", "")
            context_parts.append(f"[{config_name} / {obj_type}: {name}]\n{text}")

        context = "\n\n---\n\n".join(context_parts)
        prompt = (
            "Ответь на вопрос пользователя на основе справочной информации конфигурации 1С.\n"
            "Если данных недостаточно, так и скажи.\n\n"
            f"Контекст:\n{context}\n\n"
            f"Вопрос: {question}"
        )
        answer = self.llm.generate(prompt)
        return {"answer": answer, "sources": hits}

    def _result_to_dict(self, result: SearchResult) -> dict[str, object]:
        row = self.indexer.get_chunk_by_id(result.chunk_id)
        if row is None:
            return {"chunk_id": result.chunk_id, "score": result.score}
        return {
            "chunk_id": result.chunk_id,
            "score": result.score,
            "text": row.get("text", ""),
            "object_type": row.get("object_type", ""),
            "name": row.get("name", ""),
            "synonym": row.get("synonym", ""),
            "configuration_name": row.get("configuration_name", ""),
            "configuration_synonym": row.get("configuration_synonym", ""),
            "md_path": row.get("md_path", ""),
            "chunk_index": row.get("chunk_index", 0),
        }


class _SearchEmbeddingProvider:
    """Convert provider failures during search into EmbeddingUnavailableError."""

    def __init__(self, inner: EmbeddingProvider) -> None:
        self._inner = inner

    @property
    def dimension(self) -> int:
        try:
            return self._inner.dimension
        except Exception as exc:
            raise embedding_unavailable_error(exc) from exc

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        try:
            return self._inner.embed_documents(texts)
        except EmbeddingUnavailableError:
            raise
        except Exception as exc:
            raise embedding_unavailable_error(exc) from exc

    def embed_query(self, text: str) -> list[float]:
        try:
            return self._inner.embed_query(text)
        except EmbeddingUnavailableError:
            raise
        except Exception as exc:
            raise embedding_unavailable_error(exc) from exc


def _assert_path_inside_parent(path: Path, parent: Path) -> Path:
    """Return resolved path if it is a strict subdirectory of parent."""
    resolved = path.resolve()
    parent_resolved = parent.resolve()
    if resolved == parent_resolved or not resolved.is_relative_to(parent_resolved):
        msg = f"Отказ удалять путь вне каталога слота: {path}"
        raise ValueError(msg)
    return resolved


def _remove_tree_inside(path: Path, parent: Path) -> bool:
    resolved = _assert_path_inside_parent(path, parent)
    if resolved.is_dir():
        shutil.rmtree(resolved)
        return True
    return False
