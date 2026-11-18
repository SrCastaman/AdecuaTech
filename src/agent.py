import os
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langfuse.langchain import CallbackHandler
from src.classifier import get_decision_model
from src.tools import (
    extraer_datos_url_local,
    buscar_normativa_y_tarifas,
    calcular_presupuesto_tecnico,
    calcular_rampa_accesible,
    registrar_expediente,
    generar_borrador_informe,
    consultar_o_actualizar_expediente,
    generar_borrador_email_cliente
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
        extraer_datos_url_local,
        buscar_normativa_y_tarifas,
        calcular_presupuesto_tecnico,
        calcular_rampa_accesible,
        registrar_expediente,
        generar_borrador_informe,
        consultar_o_actualizar_expediente,
        generar_borrador_email_cliente
    ]

    # Harness: FilesystemBackend permite al agente leer sus Skills y trabajar con archivos
    backend = FilesystemBackend(root_dir=PROJECT_ROOT)

    system_prompt = (
        "Eres el Copiloto Técnico de AdecúaTech Ingeniería S.L., especialista exclusivamente en licencias de apertura, "
        "captación de locales y normativa española (CTE). Si el usuario pregunta por temas ajenos a la ingeniería, "
        "arquitectura o locales comerciales (recetas, literatura, deportes), rechaza responder amablemente. "
        "Dispones de 4 Skills especializadas en skills/: "
        "1) 'captacion-inmueble': Si te pasan una URL de un local, llama primero a `extraer_datos_url_local`. "
        "2) 'viabilidad-local': Ante cualquier duda normativa consulta SIEMPRE `buscar_normativa_y_tarifas`. "
        "Cuando analices un local concreto (actividad y m²), ejecuta `buscar_normativa_y_tarifas` y `calcular_presupuesto_tecnico`, "
        "luego `registrar_expediente`, y finalmente `generar_borrador_informe` usando el ID exacto devuelto. "
        "3) 'medidas-correctoras': Si preguntan cómo subsanar defectos (escalones, ruido, aseos), usa `calcular_rampa_accesible` y `buscar_normativa_y_tarifas`. "
        "4) 'gestion-expedientes': Para aprobar/consultar expedientes y redactar correos al cliente, usa `consultar_o_actualizar_expediente` y `generar_borrador_email_cliente`."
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