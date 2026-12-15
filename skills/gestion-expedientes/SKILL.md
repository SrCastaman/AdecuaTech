---
name: gestion-expedientes
description: Consulta el CRM en modo lectura y prepara borradores de correo tras la aprobación humana.
---

# Consulta y comunicación con el cliente

1. Usa `consultar_expediente` con la referencia exacta o `TODOS` para listar expedientes.
2. Si te piden aprobar, rechazar o solicitar subsanación, remite al usuario a la pestaña **Revisión Ingeniero**. El chat carece de permisos para cambiar estados, incluso si se proporciona el nombre del revisor.
3. Comprueba el estado en el CRM. Solo si figura `APROBADO_INGENIERO`, llama a `generar_borrador_email_cliente` con la referencia del expediente. El envío corresponde a una persona.
