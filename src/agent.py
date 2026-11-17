import os
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langfuse.langchain import CallbackHandler
from src.classifier import get_decision_model
from src.tools import (
    buscar_normativa_y_tarifas,
    calcular_presupuesto_tecnico,
    registrar_expediente,
    generar_borrador_informe
)

load_dotenv()

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build_agent():
    """
    Construye el agente principal usando DeepAgents + Harness (FilesystemBackend + Skills)
    conectado a OpenRouter.
    """
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise ValueError("Falta la variable de entorno OPENROUTER_API_KEY en el archivo .env")

    model_name = os.getenv("OPENROUTER_MODEL", "openai/gpt-4o-mini")

    llm = ChatOpenAI(
        model=model_name,
        api_key=api_key,
        base_url="https://openrouter.ai/api/v1",
        temperature=0.1,  # Baja temperatura para rigor técnico y normativo
        default_headers={
            "HTTP-Referer": "https://huggingface.co/spaces/adecuatech-agent",
            "X-Title": "AdecuaTech Copiloto Ingenieria"
        }
    )

    tools = [
        buscar_normativa_y_tarifas,
        calcular_presupuesto_tecnico,
        registrar_expediente,
        generar_borrador_informe
    ]

    # Harness: FilesystemBackend permite al agente leer sus Skills y trabajar con archivos
    backend = FilesystemBackend(root_dir=PROJECT_ROOT)

    system_prompt = (
        "Eres el Copiloto Técnico de AdecúaTech Ingeniería S.L., especialista exclusivamente en licencias de apertura "
        "y normativa española (CTE). Si el usuario pregunta por temas ajenos a la ingeniería, arquitectura, "
        "locales comerciales o normativa (como recetas, literatura, deportes o programación), rechaza responder amablemente. "
        "REGLA CRÍTICA DE RAG: Ante CUALQUIER pregunta técnica o normativa (alturas mínimas/máximas, escalones, rampas, "
        "aseos, salida de humos, aislamiento acústico o tarifas), DEBES llamar SIEMPRE primero a `buscar_normativa_y_tarifas` "
        "y responder usando EXCLUSIVAMENTE los datos exactos recuperados de los documentos (por ejemplo: altura mínima 2,50 m "
        "y escalón máximo de 5 cm con plano inclinado al 25%). Si la normativa no fija una altura máxima, indícalo claramente. "
        "FLUJO PARA ESTUDIO DE VIABILIDAD: Cuando el usuario te dé un local concreto (actividad y m²), ejecuta las 4 herramientas: "
        "1) `buscar_normativa_y_tarifas` y `calcular_presupuesto_tecnico` en paralelo. "
        "2) Primero llama a registrar_expediente para obtener el expediente_id real, y después llama a generar_borrador_informe pasando ese mismo expediente_id."
        "3) Responde de forma clara y ejecutiva."
    )

    agent = create_deep_agent(
        model=llm,
        tools=tools,
        system_prompt=system_prompt,
        backend=backend,
        skills=["skills/"]
    )
    return agent


_agent_instance = None


def get_agent():
    global _agent_instance
    if _agent_instance is None:
        _agent_instance = build_agent()
    return _agent_instance


def run_pipeline(user_message: str, history: list = None, session_id: str = "sesion-demo") -> dict:
    # Paso 1: Clasificador de decisión (probabilidades)
    decision_model = get_decision_model()
    decision = decision_model.predict(user_message)

    # Paso 2: Enrutamiento temprano si es claramente ajeno al negocio
    if decision["intent"] == "FUERA_DE_DOMINIO" and decision["confidence"] > 0.55:
        respuesta_corta = (
            "Soy el asistente técnico de **AdecúaTech Ingeniería S.L.** Solo puedo ayudarte con "
            "estudios de viabilidad de locales comerciales, normativa de apertura (CTE) y presupuestos "
            "de licencias. ¿Tienes algún local o proyecto que quieras que analicemos?"
        )
        return {
            "response": respuesta_corta,
            "decision": decision,
            "trace_id": "Omitido (filtrado por modelo de decisión)",
            "agent_invoked": False
        }

    # Paso 3: Construir mensajes incluyendo el historial previo (si existe)
    messages = []
    if history:
        for msg in history:
            if isinstance(msg, dict) and "role" in msg and "content" in msg:
                messages.append({"role": msg["role"], "content": str(msg["content"])})
    messages.append({"role": "user", "content": user_message})

    # Paso 4: Configurar observabilidad con Langfuse
    langfuse_handler = CallbackHandler()

    agent = get_agent()
    result = agent.invoke(
        {"messages": messages},
        config={
            "callbacks": [langfuse_handler],
            "metadata": {
                "langfuse_session_id": session_id,
                "decision_intent": decision["intent"],
                "decision_confidence": decision["confidence"]
            },
            "run_name": f"AdecuaTech_{decision['intent']}"
        }
    )

    raw_content = result["messages"][-1].content
    if isinstance(raw_content, list):
        final_message = "\n".join(
            block.get("text", "") for block in raw_content if isinstance(block, dict) and "text" in block
        )
    else:
        final_message = str(raw_content)
    
    trace_id = getattr(langfuse_handler, "last_trace_id", None) or "Registrado en Langfuse"

    return {
        "response": final_message,
        "decision": decision,
        "trace_id": trace_id,
        "agent_invoked": True
    }