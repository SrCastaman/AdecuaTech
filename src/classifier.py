import os
from transformers import pipeline

# Etiquetas candidatas para el enrutamiento
LABELS = [
    "estudio de viabilidad o presupuesto para abrir un local comercial",
    "consulta general sobre normativa de construccion, licencias o precios",
    "conversacion general o tema ajeno a la ingenieria y apertura de negocios"
]

LABEL_MAP = {
    LABELS[0]: "ESTUDIO_VIABILIDAD",
    LABELS[1]: "CONSULTA_NORMATIVA",
    LABELS[2]: "FUERA_DE_DOMINIO"
}


class IntentDecisionModel:
    """
    Modelo de decisión ligero basado en Transformers (Zero-Shot NLI).
    Calcula la distribución de probabilidad sobre las intenciones del usuario
    antes de invocar al agente principal (ahorro de costes y control de flujo).
    """

    def __init__(self, model_name: str = "MoritzLaurer/mDeBERTa-v3-base-mnli-xnli"):
        print(f"[DecisionModel] Cargando modelo de decisión: {model_name}...")
        self.classifier = pipeline(
            "zero-shot-classification",
            model=model_name,
            device=-1  # CPU (-1) para compatibilidad total en Hugging Face Spaces gratuitos
        )

    def predict(self, text: str) -> dict:
        """
        Devuelve la clase ganadora, su probabilidad y el diccionario completo de probabilidades.
        """
        result = self.classifier(
            text,
            candidate_labels=LABELS,
            hypothesis_template="Este mensaje trata sobre {}."
        )

        # Mapear probabilidades limpias
        probs = {}
        for label, score in zip(result["labels"], result["scores"]):
            short_key = LABEL_MAP[label]
            probs[short_key] = round(float(score), 4)

        top_intent = LABEL_MAP[result["labels"][0]]
        top_score = round(float(result["scores"][0]), 4)

        return {
            "intent": top_intent,
            "confidence": top_score,
            "probabilities": probs
        }


# Singleton para evitar recargar el modelo en cada interacción
_decision_model = None


def get_decision_model() -> IntentDecisionModel:
    global _decision_model
    if _decision_model is None:
        _decision_model = IntentDecisionModel()
    return _decision_model


if __name__ == "__main__":
    # Prueba rápida standalone
    model = get_decision_model()
    pruebas = [
        "Quiero abrir una cafetería de 80 metros cuadrados sin salida de humos",
        "¿Qué altura mínima exige el CTE para un local comercial?",
        "¿Me puedes dar una receta de tortilla de patatas?"
    ]
    for p in pruebas:
        print(f"\nPrompt: {p}")
        print("Decisión:", model.predict(p))