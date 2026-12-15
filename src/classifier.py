import os
import re
from threading import Lock

import numpy as np

# Etiquetas candidatas para el enrutamiento
LABELS = [
    "estudio de viabilidad o presupuesto para abrir un local comercial",
    "consulta general sobre normativa de construccion, licencias o precios",
    "conversacion general o tema ajeno a la ingenieria y apertura de negocios",
]

LABEL_MAP = {
    LABELS[0]: "ESTUDIO_VIABILIDAD",
    LABELS[1]: "CONSULTA_NORMATIVA",
    LABELS[2]: "FUERA_DE_DOMINIO",
}

DOMAIN_HINT_PATTERN = re.compile(
    r"(exp-\d{4}-|https?://|\bm2\b|m²|local|licencia|cte|rampa|escal[oó]n|"
    r"aseo|pmr|humos|ac[uú]stic|ruido|presupuesto|expediente|aprobar|rechazar|"
    r"ingenier|correo|email|cl[ií]nica|cafeter|restaurante|tienda|gimnasio)",
    re.IGNORECASE,
)


def should_block_out_of_domain(
    decision: dict,
    user_message: str,
    history: list | None = None,
) -> bool:
    """
    Determina si un mensaje debe cortocircuitarse antes de invocar al LLM.
    Evita bloquear seguimientos cortos en conversaciones técnicas ya iniciadas.
    """
    if decision.get("intent") != "FUERA_DE_DOMINIO":
        return False

    if DOMAIN_HINT_PATTERN.search(user_message):
        return False

    confidence = float(decision.get("confidence", 0.0))
    has_active_history = bool(history and len(history) > 0)

    # En mitad de una conversación técnica, exigir mucha mayor confianza para cortar
    threshold = 0.85 if has_active_history else 0.55
    return confidence > threshold


# Cada fila contiene ejemplos de una intención en el mismo orden que LABELS.
EXAMPLES = (
    ("Quiero abrir un negocio en este local", "¿Es viable una cafetería de 80 m²?",
     "Presupuesto de licencia y obras de adaptación", "Consulta el expediente y prepara el correo al cliente"),
    ("¿Qué exige la normativa de accesibilidad?", "¿Qué altura mínima exige el CTE?",
     "Aislamiento acústico y ruido en locales", "Requisitos de licencias municipales y tarifas"),
    ("Dame una receta de cocina", "¿Cómo se prepara un gazpacho?", "Resultados de fútbol y deportes",
     "Cuéntame un chiste o un cuento", "¿Qué tiempo hará mañana?", "Hola, ¿cómo estás?"),
)


def _unit_vectors(vectors):
    matrix = np.asarray(vectors, dtype=np.float32)
    return matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-8)


class IntentDecisionModel:
    """Comparación semántica con MiniLM o clasificación zero-shot con mDeBERTa."""

    def __init__(self, model_name: str = "MoritzLaurer/mDeBERTa-v3-base-mnli-xnli"):
        mode = os.getenv("ADECUATECH_CLASSIFIER", "shared").strip().lower()
        self.classifier = None
        if mode == "shared":
            from src.rag import get_embedding_function

            self.embed = get_embedding_function()
            self.references = [_unit_vectors(self.embed(list(group))) for group in EXAMPLES]
            return
        if mode != "nli":
            raise ValueError("ADECUATECH_CLASSIFIER debe ser shared o nli")

        from transformers import pipeline

        print(f"[DecisionModel] Cargando modelo de decisión: {model_name}...")
        self.classifier = pipeline(
            "zero-shot-classification",
            model=model_name,
            device=-1,  # CPU (-1) para compatibilidad en entornos sin GPU
        )

    def predict(self, text: str, history: list | None = None) -> dict:
        """
        Devuelve la intención ganadora y las puntuaciones relativas de todas las clases.
        Si hay historial previo y el mensaje es un seguimiento corto, incorpora contexto breve.
        """
        eval_text = text.strip()
        if history and len(eval_text) < 80 and not DOMAIN_HINT_PATTERN.search(eval_text):
            last_user_msgs = []
            for m in history:
                if isinstance(m, dict) and m.get("role") == "user":
                    raw = m.get("content", "")
                    if isinstance(raw, list):
                        raw = " ".join(
                            str(b.get("text", "")) for b in raw if isinstance(b, dict)
                        )
                    last_user_msgs.append(str(raw))
            if last_user_msgs:
                eval_text = f"Contexto previo: {last_user_msgs[-1][:200]}. Seguimiento: {eval_text}"

        if self.classifier is None:
            # La mejor coincidencia de cada grupo determina su puntuación.
            query = _unit_vectors(self.embed([eval_text]))[0]
            scores = np.array([max(group @ query) for group in self.references])
            # Softmax con temperatura 0,1. Son pesos relativos, no probabilidades calibradas.
            weights = np.exp((scores - scores.max()) / 0.1)
            probs = {LABEL_MAP[label]: round(float(w), 4)
                     for label, w in zip(LABELS, weights / weights.sum())}
            intent = max(probs, key=probs.get)
            return {"intent": intent, "confidence": probs[intent], "probabilities": probs}

        result = self.classifier(
            eval_text,
            candidate_labels=LABELS,
            hypothesis_template="Este mensaje trata sobre {}.",
        )

        probs = {}
        for label, score in zip(result["labels"], result["scores"]):
            short_key = LABEL_MAP[label]
            probs[short_key] = round(float(score), 4)

        top_intent = LABEL_MAP[result["labels"][0]]
        top_score = round(float(result["scores"][0]), 4)

        return {
            "intent": top_intent,
            "confidence": top_score,
            "probabilities": probs,
        }


_decision_lock = Lock()
_decision_model = None


def get_decision_model() -> IntentDecisionModel:
    global _decision_model
    with _decision_lock:
        if _decision_model is None:
            _decision_model = IntentDecisionModel()
    return _decision_model


if __name__ == "__main__":
    model = get_decision_model()
    pruebas = [
        "Quiero abrir una cafetería de 80 metros cuadrados sin salida de humos",
        "¿Qué altura mínima exige el CTE para un local comercial?",
        "¿Me puedes dar una receta de tortilla de patatas?",
    ]
    for p in pruebas:
        print(f"\nPrompt: {p}")
        print("Decisión:", model.predict(p))
