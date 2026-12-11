---
name: gestion-expedientes
description: Consulta expedientes registrados en el CRM de AdecúaTech, actualiza su estado tras la validación humana del ingeniero colegiado y redacta el correo comercial oficial para el cliente.
---

# Protocolo de Gestión de Expedientes y Comunicación con Cliente

Usa este protocolo cuando el usuario pida consultar un expediente existente (`EXP-2026-...`), aprobarlo/rechazarlo tras revisión técnica o preparar el correo de respuesta al cliente.

## Flujo de Trabajo
1. **Consulta / Actualización:** Usa `consultar_o_actualizar_expediente` para leer los datos actuales del expediente (`EXP-YYYY-XXXXXX` o `'TODOS'`) o cambiar su estado (`APROBADO_INGENIERO`, `RECHAZADO_INVIABLE`, `EN_SUBSANACION`).
   - **Regla HITL:** para cambiar el estado es obligatorio pasar `ingeniero_revisor` (nombre o nº de colegiado). Si el usuario no lo facilita, pídelo y no actualices el expediente.
2. **Borrador de Email (Regla estricta HITL):** Solo debes llamar a `generar_borrador_email_cliente` cuando el expediente esté en estado `APROBADO_INGENIERO` (o si el ingeniero revisor lo solicita explícitamente). Nunca envíes ni redactes un presupuesto definitivo para el cliente mientras el expediente siga en `PENDIENTE_REVISION_INGENIERO`. Pasa obligatoriamente el `expediente_id` exacto (`EXP-YYYY-XXXXXX`), **nunca** el estado del expediente.