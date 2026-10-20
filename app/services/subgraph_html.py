from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any


VIS_NETWORK_URL = "https://unpkg.com/vis-network@9.1.9/standalone/umd/vis-network.min.js"
MAX_RELATED_NODES = 30
LABEL_LIMIT = 40

GROUP_STYLES = {
    "EMPRESA": {"color": "#1f6feb", "shape": "star", "size": 30},
    "RELACIONADA": {"color": "#8957e5", "shape": "dot", "size": 16},
    "SOCIO": {"color": "#2da44e", "shape": "diamond", "size": 14},
    "ENDERECO": {"color": "#bf8700", "shape": "square", "size": 12},
    "TELEFONE": {"color": "#cf222e", "shape": "triangle", "size": 12},
    "EMAIL": {"color": "#0a7ea4", "shape": "triangleDown", "size": 12},
    "GENERICO": {"color": "#8c959f", "shape": "dot", "size": 10},
}


def short(text: str | None) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= LABEL_LIMIT else value[: LABEL_LIMIT - 1] + "…"


def build_graph(report: dict[str, Any], max_related: int = MAX_RELATED_NODES) -> dict[str, list]:
    center = f"C{report['cnpj_basico']}"
    nodes: list[dict[str, Any]] = [
        {
            "id": center,
            "label": short(report["empresa"]["razao_social"] or report["cnpj_basico"]),
            "title": f"{report['cnpj_basico']} | IC {report['indice_confianca']:.2f}",
            "group": "EMPRESA",
        }
    ]
    edges: list[dict[str, Any]] = []
    entity_nodes: set[str] = set()

    for entity in report["entidades"]:
        node_id = f"E{entity['id']}"
        entity_nodes.add(node_id)
        nodes.append(
            {
                "id": node_id,
                "label": short(entity["descricao"]),
                "title": f"{entity['tipo']} | {entity['company_count']} empresa(s)",
                "group": "GENERICO" if entity["generico"] else entity["tipo"],
            }
        )
        edges.append({"from": center, "to": node_id})

    for item in report["empresas_relacionadas"][:max_related]:
        node_id = f"R{item['cnpj_basico']}"
        nodes.append(
            {
                "id": node_id,
                "label": short(item.get("razao_social") or item["cnpj_basico"]),
                "title": f"{item['cnpj_basico']} | peso {item['peso']:.3f} | {', '.join(item['tipos'])}",
                "group": "RELACIONADA",
            }
        )
        for entity_id in dict.fromkeys(item["entidades"]):
            if f"E{entity_id}" in entity_nodes:
                edges.append({"from": node_id, "to": f"E{entity_id}"})
        for relation in ("CONTROLADORA", "PARTICIPACAO"):
            if relation in item["tipos"]:
                edges.append(
                    {
                        "from": node_id if relation == "CONTROLADORA" else center,
                        "to": center if relation == "CONTROLADORA" else node_id,
                        "arrows": "to",
                        "dashes": True,
                        "label": "socia de",
                    }
                )

    return {"nodes": nodes, "edges": edges}


def write_subgraph_html(report: dict[str, Any], path: Path) -> None:
    graph = json.dumps(build_graph(report), ensure_ascii=False).replace("</", "<\\/")
    groups = json.dumps(
        {
            name: {"color": style["color"], "shape": style["shape"], "size": style["size"]}
            for name, style in GROUP_STYLES.items()
        }
    )
    title = html.escape(f"Subgrafo {report['cnpj_basico']}")
    legend = "".join(
        f'<span><i style="background:{style["color"]}"></i>{name.lower()}</span>'
        for name, style in GROUP_STYLES.items()
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<script src="{VIS_NETWORK_URL}"></script>
<style>
  :root {{ --bg: #ffffff; --fg: #1f2328; --muted: #59636e; }}
  @media (prefers-color-scheme: dark) {{ :root {{ --bg: #0d1117; --fg: #e6edf3; --muted: #9198a1; }} }}
  body {{ margin: 0; font: 14px system-ui, sans-serif; background: var(--bg); color: var(--fg); }}
  header {{ padding: 12px 16px; }}
  header p {{ margin: 4px 0 0; color: var(--muted); }}
  .legend span {{ margin-right: 12px; white-space: nowrap; }}
  .legend i {{ display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 4px; }}
  #graph {{ height: calc(100vh - 90px); }}
</style>
</head>
<body>
<header>
  <strong>{html.escape(report["empresa"]["razao_social"] or report["cnpj_basico"])}</strong>
  — IC {report["indice_confianca"]:.2f} ({html.escape(report["classificacao"])})
  <p class="legend">{legend}</p>
</header>
<div id="graph"></div>
<script>
  const data = {graph};
  const options = {{
    groups: {groups},
    nodes: {{ font: {{ color: getComputedStyle(document.body).color }} }},
    edges: {{ color: {{ color: "#8c959f" }}, smooth: false }},
    physics: {{ stabilization: {{ iterations: 300 }}, barnesHut: {{ springLength: 120 }} }},
  }};
  new vis.Network(document.getElementById("graph"),
    {{ nodes: new vis.DataSet(data.nodes), edges: new vis.DataSet(data.edges) }}, options);
</script>
</body>
</html>
""",
        encoding="utf-8",
    )
