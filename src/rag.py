from threading import Lock
import glob
import hashlib
import json
import os
import re
import chromadb
from chromadb.utils import embedding_functions

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "normativa")
CHROMA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "chroma_db")
COLLECTION_NAME = "normativa_adecuatech"
MANIFEST_FILENAME = "rag_manifest.json"
DEFAULT_EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9áéíóúüñ]+", text.lower()))


_embedding_lock = Lock()
_embedding_fn = None


def get_embedding_function():
    """Una instancia de MiniLM por proceso, incluso si llegan dos consultas a la vez."""
    global _embedding_fn
    with _embedding_lock:
        if _embedding_fn is None:
            _embedding_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
                model_name=DEFAULT_EMBEDDING_MODEL
            )
        return _embedding_fn


class NormativaRAG:
    """
    Gestor RAG sobre ChromaDB para las ordenanzas municipales, CTE y tarifas de AdecúaTech.
    Usa distancia coseno, reindexado automático por hash SHA-256 y re-ranking híbrido léxico-semántico.
    """

    def __init__(
        self,
        data_dir: str = DATA_DIR,
        chroma_dir: str = CHROMA_DIR,
        collection_name: str = COLLECTION_NAME,
        embedding_fn=None,
    ):
        self.data_dir = data_dir
        self.chroma_dir = chroma_dir
        self.collection_name = collection_name
        self.manifest_path = os.path.join(self.chroma_dir, MANIFEST_FILENAME)

        os.makedirs(self.chroma_dir, exist_ok=True)
        self.client = chromadb.PersistentClient(path=self.chroma_dir)
        self.embedding_fn = embedding_fn or get_embedding_function()
        self.collection = self.client.get_or_create_collection(
            name=self.collection_name,
            embedding_function=self.embedding_fn,
            metadata={"hnsw:space": "cosine"},
        )

        self.sync_index()

    def _compute_files_manifest(self) -> dict[str, str]:
        """Calcula los hashes SHA-256 de los archivos .md en data_dir."""
        md_files = sorted(glob.glob(os.path.join(self.data_dir, "*.md")))
        manifest: dict[str, str] = {}
        for filepath in md_files:
            filename = os.path.basename(filepath)
            with open(filepath, "rb") as f:
                manifest[filename] = hashlib.sha256(f.read()).hexdigest()
        return manifest

    def _load_saved_manifest(self) -> dict[str, str] | None:
        if not os.path.exists(self.manifest_path):
            return None
        try:
            with open(self.manifest_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except (json.JSONDecodeError, OSError):
            return None

    def _save_manifest(self, manifest: dict[str, str]) -> None:
        with open(self.manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, ensure_ascii=False)

    def sync_index(self) -> bool:
        """
        Reindexa automáticamente si la colección está vacía, si usa un espacio distinto
        a coseno o si han cambiado los documentos Markdown en disco.
        Devuelve True si se realizó reindexado.
        """
        current_manifest = self._compute_files_manifest()
        saved_manifest = self._load_saved_manifest()
        space = (self.collection.metadata or {}).get("hnsw:space")

        needs_reindex = (
            self.collection.count() == 0
            or space != "cosine"
            or saved_manifest != current_manifest
        )

        if not needs_reindex:
            return False

        # Recrear la colección limpia para asegurar espacio coseno y evitar fragmentos huérfanos
        if space != "cosine" or self.collection.count() > 0:
            self.client.delete_collection(name=self.collection_name)
            self.collection = self.client.get_or_create_collection(
                name=self.collection_name,
                embedding_function=self.embedding_fn,
                metadata={"hnsw:space": "cosine"},
            )

        self.index_documents()
        self._save_manifest(current_manifest)
        return True

    def _chunk_markdown(self, text: str, source_file: str) -> list[dict]:
        """
        Divide un archivo Markdown por secciones (##), conservando también cualquier
        introducción previa al primer ## y manteniendo el título principal (#) como contexto.
        """
        lines = text.splitlines()
        doc_title = ""
        intro_lines: list[str] = []
        sections: list[str] = []
        current_section: list[str] = []

        for line in lines:
            if line.startswith("# ") and not doc_title:
                doc_title = line.replace("# ", "").strip()
            elif line.startswith("## "):
                if current_section:
                    sections.append("\n".join(current_section).strip())
                elif intro_lines:
                    intro_text = "\n".join(intro_lines).strip()
                    if intro_text:
                        header = f"Documento: {doc_title}\n" if doc_title else ""
                        sections.append(f"{header}{intro_text}".strip())
                    intro_lines = []
                prefix = f"Documento: {doc_title}" if doc_title else "Documento"
                current_section = [prefix, line]
            else:
                if current_section:
                    current_section.append(line)
                elif line.strip():
                    intro_lines.append(line)

        if current_section:
            sections.append("\n".join(current_section).strip())
        elif intro_lines:
            intro_text = "\n".join(intro_lines).strip()
            if intro_text:
                header = f"Documento: {doc_title}\n" if doc_title else ""
                sections.append(f"{header}{intro_text}".strip())

        chunks = []
        for idx, sec in enumerate(sections):
            if len(sec.strip()) > 30:
                chunks.append({
                    "id": f"{source_file}_sec_{idx}",
                    "text": sec,
                    "metadata": {"source": source_file, "document": doc_title},
                })
        return chunks

    def index_documents(self):
        """Lee los archivos Markdown de data/normativa y los carga en ChromaDB."""
        md_files = sorted(glob.glob(os.path.join(self.data_dir, "*.md")))
        if not md_files:
            raise FileNotFoundError(f"No se encontraron archivos .md en {self.data_dir}")

        all_ids, all_docs, all_metas = [], [], []

        for filepath in md_files:
            filename = os.path.basename(filepath)
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()

            chunks = self._chunk_markdown(content, filename)
            for c in chunks:
                all_ids.append(c["id"])
                all_docs.append(c["text"])
                all_metas.append(c["metadata"])

        if all_ids:
            self.collection.add(
                ids=all_ids,
                documents=all_docs,
                metadatas=all_metas,
            )
            print(f"[RAG] Indexados {len(all_ids)} fragmentos normativos en ChromaDB.")

    def search(self, query: str, n_results: int = 3) -> str:
        """
        Busca los fragmentos normativos más relevantes mediante búsqueda semántica (coseno)
        combinada con un re-ranking léxico ligero para siglas y códigos técnicos (ej. DB-SUA, DB-HR).
        """
        total_docs = self.collection.count()
        if total_docs == 0:
            return "No hay documentos normativos indexados en la base documental."

        fetch_k = min(total_docs, max(n_results * 2, 8))
        results = self.collection.query(
            query_texts=[query],
            n_results=fetch_k,
        )

        if not results["documents"] or not results["documents"][0]:
            return "No se encontró normativa relevante para esa consulta."

        query_tokens = _tokenize(query)
        scored_items = []
        for doc, meta, dist in zip(
            results["documents"][0],
            results["metadatas"][0],
            results["distances"][0],
        ):
            semantic_sim = max(0.0, min(1.0, 1.0 - float(dist)))
            doc_tokens = _tokenize(doc)
            lexical_overlap = (
                len(query_tokens & doc_tokens) / len(query_tokens)
                if query_tokens
                else 0.0
            )
            hybrid_score = round(0.8 * semantic_sim + 0.2 * lexical_overlap, 3)
            scored_items.append((hybrid_score, semantic_sim, doc, meta))

        scored_items.sort(key=lambda x: x[0], reverse=True)
        top_items = scored_items[:n_results]

        formatted_chunks = []
        for hybrid_score, semantic_sim, doc, meta in top_items:
            formatted_chunks.append(
                f"--- Fuente: {meta['source']} (relevancia: {hybrid_score:.2f}, semántica: {semantic_sim:.2f}) ---\n{doc}"
            )

        return "\n\n".join(formatted_chunks)


_rag_lock = Lock()
_rag_instance = None


def get_rag() -> NormativaRAG:
    global _rag_instance
    with _rag_lock:
        if _rag_instance is None:
            _rag_instance = NormativaRAG()
    return _rag_instance


if __name__ == "__main__":
    rag = get_rag()
    print(rag.search("altura mínima local comercial y salida de humos cafetería", n_results=2))
