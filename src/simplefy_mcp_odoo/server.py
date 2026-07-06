"""
Simplefy MCP Odoo — Model Context Protocol Server for Odoo.

Conecta cualquier MCP client (Claude Desktop, Cursor, VS Code) a Odoo
usando los gateways n8n de Simpledigital (odoo-read/write/call).

Uso:
  uvx simplefy-mcp-odoo
  python -m simplefy_mcp_odoo.server

Variables de entorno:
  SIMPLEFY_GATEWAY_URL — URL base de los gateways n8n (default: http://n8n:5678/webhook)
  SIMPLEFY_API_KEY     — API key para autenticacion (opcional)
"""

import os, json, sys, logging
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

# ── Config ──
GATEWAY_URL = os.getenv("SIMPLEFY_GATEWAY_URL", "http://n8n:5678/webhook")
API_KEY = os.getenv("SIMPLEFY_API_KEY", "")

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("simplefy-mcp-odoo")

mcp = FastMCP("simplefy-odoo")


# ═══════════════════════════════════════════════════════
#  HELPERS
# ═══════════════════════════════════════════════════════

async def gateway(action: str, body: dict) -> Any:
    """Llama a un gateway n8n de Simplefy y extrae el resultado."""
    url = f"{GATEWAY_URL}/{action}"
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    logger.info("MCP -> n8n: %s %s", action, json.dumps(body, default=str)[:200])
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(url, json=body, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    if isinstance(data, list) and len(data) > 0:
        data = data[0].get("json", data[0])
    return data


def _extract(result: Any) -> Any:
    """Extrae el resultado real de la respuesta del gateway odoo-call."""
    if isinstance(result, dict):
        return result.get("result", result)
    return result


# ═══════════════════════════════════════════════════════
#  RESOURCES — introspeccion en vivo
# ═══════════════════════════════════════════════════════

@mcp.resource("odoo://models")
async def list_models() -> str:
    """Lista todos los modelos disponibles en la instancia Odoo conectada.
    Se consulta EN VIVO contra ir.model — siempre refleja la realidad,
    incluyendo modulos custom instalados.
    """
    result = await gateway("odoo-call", {
        "model": "ir.model",
        "method": "search_read",
        "args": [[], ["model", "name", "state"]],
        "kwargs": {"order": "model"}
    })
    models = _extract(result)
    return json.dumps(models, indent=2, default=str, ensure_ascii=False)


@mcp.resource("odoo://models/{model}/fields")
async def get_fields(model: str) -> str:
    """Obtiene los campos (nombre, tipo, etiqueta, requerido, relaciones)
    de un modelo Odoo. Se consulta EN VIVO via fields_get().
    """
    result = await gateway("odoo-call", {
        "model": model,
        "method": "fields_get",
        "args": [],
        "kwargs": {}
    })
    fields = _extract(result)
    simplified = {}
    for name, info in fields.items():
        simplified[name] = {
            "type": info.get("type", ""),
            "string": info.get("string", ""),
            "required": info.get("required", False),
            "readonly": info.get("readonly", False),
            "relation": info.get("relation", ""),
        }
    return json.dumps(simplified, indent=2, ensure_ascii=False)


# ═══════════════════════════════════════════════════════
#  TOOLS — CRUD generico para cualquier modelo Odoo
# ═══════════════════════════════════════════════════════

@mcp.tool()
async def odoo_search(
    model: str,
    domain: list | None = None,
    fields: list | None = None,
    offset: int = 0,
    limit: int = 20
) -> str:
    """Busca registros en Odoo con dominio, campos, offset y limite.

    Usa el gateway odoo-read (search_read).

    Args:
        model: Nombre tecnico del modelo (ej. 'sale.order', 'res.partner')
        domain: Dominio de busqueda (ej. [['state','=','posted']])
        fields: Lista de campos a obtener (vacio = todos)
        offset: Desde que registro empezar
        limit: Maximo de registros (default 20)
    """
    domain = domain or []
    fields = fields or []
    result = await gateway("odoo-read", {
        "model": model, "domain": domain, "fields": fields, "limit": limit
    })
    return json.dumps(result, indent=2, default=str, ensure_ascii=False)


@mcp.tool()
async def odoo_read_group(
    model: str,
    domain: list | None = None,
    fields: list | None = None,
    groupby: list | None = None,
) -> str:
    """Agrupa y totaliza registros (sum, count, avg) agrupados por campos.

    Usa el metodo read_group de Odoo. Ideal para dashboards y totales.

    Args:
        model: Nombre tecnico del modelo
        domain: Dominio de filtro (default: [])
        fields: Campos a agregar con sufijo :sum, :count, :avg
        groupby: Campos por los que agrupar
    """
    domain = domain or []
    fields = fields or ["id:count"]
    groupby = groupby or []
    result = await gateway("odoo-call", {
        "model": model,
        "method": "read_group",
        "args": [domain, fields, groupby],
        "kwargs": {"lazy": False}
    })
    return json.dumps(_extract(result), indent=2, default=str, ensure_ascii=False)


@mcp.tool()
async def odoo_create(model: str, values: dict) -> str:
    """Crea un NUEVO registro en Odoo.

    Args:
        model: Modelo donde crear (ej. 'res.partner')
        values: Diccionario con los valores del registro
    """
    result = await gateway("odoo-write", {
        "model": model, "operation": "create", "data": values, "dry_run": False
    })
    record_id = result.get("result") if isinstance(result, dict) else result
    return json.dumps({"status": "created", "id": record_id, "model": model}, ensure_ascii=False)


@mcp.tool()
async def odoo_write(model: str, ids: list[int], values: dict) -> str:
    """Actualiza uno o mas registros existentes.

    Args:
        model: Modelo a modificar
        ids: Lista de IDs a actualizar
        values: Valores a modificar
    """
    await gateway("odoo-write", {
        "model": model, "operation": "write", "data": values,
        "dry_run": False, "ids": ids
    })
    return json.dumps({"status": "updated", "model": model, "ids": ids}, ensure_ascii=False)


@mcp.tool()
async def odoo_unlink(model: str, ids: list[int]) -> str:
    """Elimina registros de Odoo. IRREVERSIBLE — usar con cuidado.

    Args:
        model: Modelo del cual eliminar
        ids: Lista de IDs a eliminar
    """
    await gateway("odoo-write", {
        "model": model, "operation": "unlink", "data": {}, "dry_run": False, "ids": ids
    })
    return json.dumps({"status": "deleted", "model": model, "ids": ids}, ensure_ascii=False)


@mcp.tool()
async def odoo_call(
    model: str, method: str,
    args: list | None = None, kwargs: dict | None = None,
) -> str:
    """Llama CUALQUIER metodo de Odoo via JSON-RPC.

    Usa el gateway odoo-call. Para metodos especificos que no estan
    cubiertos por las otras tools.

    Args:
        model: Modelo sobre el cual llamar el metodo
        method: Nombre del metodo
        args: Argumentos posicionales (lista)
        kwargs: Argumentos con nombre (dict)
    """
    args = args or []
    kwargs = kwargs or {}
    result = await gateway("odoo-call", {
        "model": model, "method": method, "args": args, "kwargs": kwargs
    })
    return json.dumps(_extract(result), indent=2, default=str, ensure_ascii=False)


# ═══════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════

def main():
    """Punto de entrada principal del MCP server."""
    logger.info("Simplefy MCP Odoo v%s iniciando -> %s", __version__, GATEWAY_URL)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    from simplefy_mcp_odoo import __version__
    main()
