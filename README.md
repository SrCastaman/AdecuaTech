# AdecúaTech Ingeniería · Copiloto de viabilidad y licencias

AdecúaTech convierte la descripción de un local comercial en un estudio preliminar. El usuario puede pegar un anuncio o describir el negocio, la superficie y los posibles obstáculos. El agente consulta documentación, calcula presupuestos con Python y prepara un expediente para revisión humana.

> Los documentos son borradores. El profesional responsable comprueba las condiciones reales del inmueble, la normativa municipal vigente y el presupuesto antes de tomar una decisión.

## Instalación en Windows

El entorno de desarrollo usa Python 3.14.10. Las versiones de las dependencias directas están fijadas en [requirements.txt](requirements.txt). Desde PowerShell, en la raíz del proyecto, ejecuta estos comandos para una instalación nueva.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Edita `.env` y configura `OPENROUTER_API_KEY`. Deja sin configurar las variables opcionales que no uses. Arranca la aplicación con el intérprete del entorno virtual.

```powershell
.\.venv\Scripts\python.exe app.py
```

Abre la dirección local indicada en la terminal, normalmente http://127.0.0.1:7860. La primera consulta puede tardar mientras se descarga el modelo. OpenRouter requiere conexión y las llamadas pueden generar costes.

## Configuración

| Variable | Uso |
|---|---|
| `OPENROUTER_API_KEY` | Clave del proveedor del modelo generativo |
| `OPENROUTER_MODEL` | Modelo con soporte de herramientas. Por defecto `openai/gpt-4o-mini` |
| `ADECUATECH_CLASSIFIER` | `shared` por defecto o `nli` para usar el clasificador original |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` | Trazas opcionales de ejecución |
| `GRADIO_SERVER_NAME`, `GRADIO_SERVER_PORT` | Dirección y puerto del servidor local |
| `GRADIO_AUTH_USER`, `GRADIO_AUTH_PASSWORD` | Si se especifican ambos valores se activa el acceso con contraseña a toda la interfaz |
| `GRADIO_SHARE` | Por defecto `false`. Usa `true` solo si quieres solicitar un enlace temporal público |

Reinicia el proceso después de cambiar la configuración. Mantén las claves fuera del repositorio. Usa datos ficticios en las demostraciones. El historial puede enviarse al proveedor del modelo y las trazas pueden incluir datos de expedientes.

## Cómo utiliza el procesamiento del lenguaje natural

1. **Clasificación de intención.** El sistema distingue estudios de viabilidad, consultas normativas y temas ajenos. El historial ayuda a interpretar seguimientos breves como «¿Y cuánto costaría?». Las consultas claramente ajenas pueden descartarse antes de llamar a OpenRouter.
2. **Recuperación documental (RAG).** MiniLM representa preguntas y fragmentos de los cinco documentos Markdown como vectores. ChromaDB recupera candidatos por distancia coseno. El sistema los reordena con un 80 % de similitud semántica y un 20 % de coincidencia léxica. Al inicializar el índice, compara hashes SHA-256 para detectar cambios.
3. **Interpretación y generación.** DeepAgents usa el modelo de OpenRouter y cuatro protocolos en [skills](skills) para decidir qué herramientas necesita. Python calcula importes y dimensiones a partir de los parámetros extraídos. El agente explica los resultados y prepara borradores.

### Memoria y elección del clasificador

- **shared** reutiliza la misma instancia local de MiniLM multilingüe para clasificación y búsqueda. Compara cada mensaje con ejemplos de las tres intenciones y normaliza las mejores similitudes con softmax. Las puntuaciones son relativas y pueden variar con los ejemplos.
- **nli** carga mDeBERTa para clasificación zero-shot. La búsqueda documental sigue usando MiniLM, por lo que ambos modelos pueden permanecer en memoria. Para recuperar este comportamiento, indica `ADECUATECH_CLASSIFIER=nli` en `.env` y reinicia.

El cambio de clasificador puede modificar las decisiones de filtrado. El modelo generativo sigue ejecutándose en OpenRouter en ambos modos. Cada proceso de Python conserva sus propias instancias.

## Arquitectura

```mermaid
flowchart TD
    UI[Gradio] --> C{Intención}
    C -->|Fuera de dominio con confianza suficiente| R[Respuesta local]
    C -->|Consulta técnica o duda| A[DeepAgents y OpenRouter]
    A --> W[Anuncios con requests y BeautifulSoup]
    A --> D[Consulta documental en ChromaDB]
    A --> P[Presupuestos y rampas en Python]
    A --> T[Registro pendiente y consulta]
    T --> DB[(SQLite)]
    A --> I[Borradores de informe]
    UI --> H[Revisión Ingeniero]
    H -->|Resolución humana| DB
    H --> I
    DB -->|Solo tras aprobación| E[Borrador de correo]
    A -.-> L[Langfuse opcional]
```

## Demostración y revisión humana

1. Pregunta «¿Qué aislamiento acústico se contempla para una cafetería?» y revisa las fuentes recuperadas.
2. Pide «Estudia un gimnasio de 240 m² con un escalón de 14 cm y sin aseo adaptado. Separa el presupuesto técnico y el de obra». Anota la referencia del expediente y abre su informe.
3. Solicita la aprobación por chat. La herramienta `consultar_expediente` solo admite un identificador o `TODOS`. El agente puede registrar expedientes pendientes, pero carece de herramienta para aprobar, rechazar o solicitar subsanación. Tampoco puede regenerar un informe que ya figure como revisado.
4. En **Revisión Ingeniero (HITL)**, selecciona el expediente, revisa el contenido, elige una resolución e indica el revisor. Al guardar, la interfaz actualiza SQLite y el informe disponible.
5. Solicita un borrador de correo para la referencia aprobada. La herramienta comprueba el estado `APROBADO_INGENIERO` en SQLite. El envío es manual.

**Límite de acceso.** Cualquier persona con acceso a la interfaz puede utilizar el panel de revisión. El nombre del revisor queda registrado, pero la aplicación no verifica su identidad profesional ni distingue roles. El CRM y los documentos son compartidos. Mantén la aplicación en un entorno de confianza.

## Pruebas y trazas

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Las pruebas cubren cálculos, almacenamiento, búsqueda, permisos de las herramientas y generación de documentos. Para comprobar la integración completa, realiza la demostración con el proveedor configurado.

Los siguientes enlaces corresponden a ejecuciones anteriores. El filtrado local termina antes de iniciar la traza de DeepAgents. Para documentar el modo actual, registra nuevas ejecuciones e indica qué clasificador utilizaste.

| Caso de prueba | Descripción | Enlace a Langfuse |
| :--- | :--- | :--- |
| 1. Captación web + Viabilidad | Análisis de local para cafetería desde URL | [Ver traza](https://cloud.langfuse.com/project/cmwkoozuy002wad0k39jh9yeo/traces/9be34748f24a1cc7f770f274b6f2ad56?observation=b95b3a637b6aba84) |
| 2. Local > 100 m² + Obra | Gimnasio de 240 m² (accesibilidad, obra y verificación *in situ*) | [Ver traza](https://cloud.langfuse.com/project/cmwkoozuy002wad0k39jh9yeo/traces/1bf4ccf0950af35dc6a6fd48d4a38822?observation=aaf3426f7f802a07) |
| 3. Consulta normativa (RAG) | Aislamiento acústico y requisitos del CTE | [Ver traza](https://cloud.langfuse.com/project/cmwkoozuy002wad0k39jh9yeo/traces/e717a4f6c64b94b816e165b25dde620e?observation=abe2cb91b9c438f6) |
| 4. Fuera de dominio | Pregunta de gazpacho (rechazo) | [Ver traza](https://cloud.langfuse.com/project/cmwkoozuy002wad0k39jh9yeo/traces/fff6ca80290ca6ae64224bdf0ab8ed7d?observation=e685d121d9aa51e7) |
| 5. Comunicación HITL | Redacción de correo tras aprobación del ingeniero | [Ver traza](https://cloud.langfuse.com/project/cmwkoozuy002wad0k39jh9yeo/traces/c4a2b196f25689bd8cee65f558b04b5e?observation=b740729d0aaaaa3a) |

## Estructura

```text
app.py                  Interfaz Gradio y panel HITL
src/agent.py            Agente DeepAgents, prompt y pipeline
src/classifier.py       Triaje zero-shot
src/rag.py              Indexación y búsqueda en ChromaDB
src/tools.py            Herramientas deterministas y documentos
src/db.py               CRM SQLite, migración y CRUD
skills/                 4 protocolos operativos del agente
data/normativa/         5 documentos de conocimiento
tests/                  Tests unitarios
outputs/                Informes, emails y base de datos local
chroma_db/              Índice vectorial persistente
```

## Límites operativos

- La base documental es orientativa y no cubre todas las ordenanzas municipales.
- La extracción usa solicitudes HTTP y procesamiento de HTML. Si el portal requiere JavaScript o bloquea la consulta, pega el texto del anuncio.
- Conserva `outputs/` en almacenamiento persistente para mantener la base SQLite, los informes y los correos. El índice de `chroma_db/` se puede reconstruir a partir de los documentos.
