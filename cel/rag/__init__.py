"""Retrieval-augmented generation: retrievers, vector stores, embeddings and slicers."""
from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "AtlasStore",
    "BaseCache",
    "CachedOllamaEmbedding",
    "CachedOpenAIEmbedding",
    "ChromaStore",
    "DiskCache",
    "EnhancedRetriever",
    "MarkdownRAG",
    "MarkdownSlicer",
    "RAGRetriever",
    "RedisCache",
    "Slice",
    "Slicer",
    "Text2VectorProvider",
    "VectorRegister",
    "VectorStore",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.rag.providers.enhanced_rag": ("EnhancedRetriever",),
    "cel.rag.providers.markdown_rag": ("MarkdownRAG",),
    "cel.rag.providers.rag_retriever": ("RAGRetriever",),
    "cel.rag.slicers.base_slicer": ("Slice", "Slicer"),
    "cel.rag.slicers.markdown.markdown": ("MarkdownSlicer",),
    "cel.rag.stores.chroma.chroma_store": ("ChromaStore",),
    "cel.rag.stores.mongo.mongo_store": ("AtlasStore",),
    "cel.rag.stores.vector_store": ("VectorRegister", "VectorStore"),
    "cel.rag.text2vec.cache.base_cache": ("BaseCache",),
    "cel.rag.text2vec.cache.disk_cache": ("DiskCache",),
    "cel.rag.text2vec.cache.redis_cache": ("RedisCache",),
    "cel.rag.text2vec.cached_ollama": ("CachedOllamaEmbedding",),
    "cel.rag.text2vec.cached_openai": ("CachedOpenAIEmbedding",),
    "cel.rag.text2vec.utils": ("Text2VectorProvider",),
}, globals())

if TYPE_CHECKING:
    from cel.rag.providers.enhanced_rag import EnhancedRetriever as EnhancedRetriever
    from cel.rag.providers.markdown_rag import MarkdownRAG as MarkdownRAG
    from cel.rag.providers.rag_retriever import RAGRetriever as RAGRetriever
    from cel.rag.slicers.base_slicer import Slice as Slice
    from cel.rag.slicers.base_slicer import Slicer as Slicer
    from cel.rag.slicers.markdown.markdown import MarkdownSlicer as MarkdownSlicer
    from cel.rag.stores.chroma.chroma_store import ChromaStore as ChromaStore
    from cel.rag.stores.mongo.mongo_store import AtlasStore as AtlasStore
    from cel.rag.stores.vector_store import VectorRegister as VectorRegister
    from cel.rag.stores.vector_store import VectorStore as VectorStore
    from cel.rag.text2vec.cache.base_cache import BaseCache as BaseCache
    from cel.rag.text2vec.cache.disk_cache import DiskCache as DiskCache
    from cel.rag.text2vec.cache.redis_cache import RedisCache as RedisCache
    from cel.rag.text2vec.cached_ollama import CachedOllamaEmbedding as CachedOllamaEmbedding
    from cel.rag.text2vec.cached_openai import CachedOpenAIEmbedding as CachedOpenAIEmbedding
    from cel.rag.text2vec.utils import Text2VectorProvider as Text2VectorProvider
