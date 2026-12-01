import re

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


class IntentDecisionModel:
    """
    Modelo de decisión ligero basado en Transformers (Zero-Shot NLI).
    Calcula la distribución de probabilidad sobre las intenciones del usuario
    antes de invocar al agente principal (ahorro de costes y control de flujo).
    """

    def __init__(self, model_name: str = "MoritzLaurer/mDeBERTa-v3-base-mnli-xnli"):
        from transformers import pipeline

        print(f"[DecisionModel] Cargando modelo de decisión: {model_name}...")
        self.classifier = pipeline(
            "zero-shot-classification",
            model=model_name,
            device=-1,  # CPU (-1) para compatibilidad en entornos sin GPU
        )

    def predict(self, text: str, history: list | None = None) -> dict:
        """
        Devuelve la clase ganadora, su probabilidad y el diccionario completo de probabilidades.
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


_decision_model = None


def get_decision_model() -> IntentDecisionModel:
    global _decision_model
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
