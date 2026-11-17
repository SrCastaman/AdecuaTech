import os
import glob
import chromadb
from chromadb.utils import embedding_functions

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "normativa")
CHROMA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "chroma_db")
COLLECTION_NAME = "normativa_adecuatech"


class NormativaRAG:
    """
    Gestor RAG sobre ChromaDB para las ordenanzas municipales, CTE y tarifas de AdecúaTech.
    """

    def __init__(self):
        self.client = chromadb.PersistentClient(path=CHROMA_DIR)
        self.embedding_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
        )
        self.collection = self.client.get_or_create_collection(
            name=COLLECTION_NAME,
            embedding_function=self.embedding_fn
        )

        # Si la colección está vacía, indexamos los documentos automáticamente
        if self.collection.count() == 0:
            self.index_documents()

    def _chunk_markdown(self, text: str, source_file: str) -> list[dict]:
        """
        Divide un archivo Markdown por secciones (##) manteniendo el título principal
        como contexto en cada fragmento.
        """
        lines = text.splitlines()
        doc_title = ""
        sections = []
        current_section = []

        for line in lines:
            if line.startswith("# ") and not doc_title:
                doc_title = line.replace("# ", "").strip()
            elif line.startswith("## "):
                if current_section:
                    sections.append("\n".join(current_section).strip())
                current_section = [f"Documento: {doc_title}", line]
            else:
                if current_section:
                    current_section.append(line)

        if current_section:
            sections.append("\n".join(current_section).strip())

        chunks = []
        for idx, sec in enumerate(sections):
            if len(sec.strip()) > 30:
                chunks.append({
                    "id": f"{source_file}_sec_{idx}",
                    "text": sec,
                    "metadata": {"source": source_file, "document": doc_title}
                })
        return chunks

    def index_documents(self):
        """Lee los archivos Markdown de data/normativa y los carga en ChromaDB."""
        md_files = sorted(glob.glob(os.path.join(DATA_DIR, "*.md")))
        if not md_files:
            raise FileNotFoundError(f"No se encontraron archivos .md en {DATA_DIR}")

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
                metadatas=all_metas
            )
            print(f"[RAG] Indexados {len(all_ids)} fragmentos normativos en ChromaDB.")

    def search(self, query: str, n_results: int = 3) -> str:
        """
        Busca los fragmentos normativos más relevantes y los devuelve formateados
        con su fuente documental para el agente.
        """
        results = self.collection.query(
            query_texts=[query],
            n_results=n_results
        )

        if not results["documents"] or not results["documents"][0]:
            return "No se encontró normativa relevante para esa consulta."

        formatted_chunks = []
        for doc, meta, dist in zip(
            results["documents"][0],
            results["metadatas"][0],
            results["distances"][0]
        ):
            formatted_chunks.append(
                f"--- Fuente: {meta['source']} (relevancia: {round(1 - dist, 2)}) ---\n{doc}"
            )

        return "\n\n".join(formatted_chunks)


_rag_instance = None


def get_rag() -> NormativaRAG:
    global _rag_instance
    if _rag_instance is None:
        _rag_instance = NormativaRAG()
    return _rag_instance


if __name__ == "__main__":
    # Prueba rápida standalone
    rag = get_rag()
    print(rag.search("altura mínima local comercial y salida de humos cafetería", n_results=2))