"""Geometric classification of detected diagrams."""

from __future__ import annotations

from core.diagram.diagram_models import DetectedDiagram, DiagramType


class DiagramClassifier:
    """Classifies a detected diagram into flowchart, block, architecture, network, or process type."""

    def classify(self, diagram: DetectedDiagram) -> DiagramType:
        shapes = diagram.active_shapes()
        connectors = diagram.active_connectors()
        labels_txt = " ".join(l.text.lower() for l in diagram.active_labels())

        if not shapes and len(connectors) < 2:
            return "ambiguous"

        has_diamond = any(s.kind == "diamond" for s in shapes)
        has_container = any(s.is_container or s.kind == "container" for s in shapes)
        has_arrows = any(c.kind in {"arrow", "double_arrow"} for c in connectors)
        has_circles = sum(1 for s in shapes if s.kind in {"circle", "ellipse"})

        if has_diamond and has_arrows:
            return "flowchart"
        if any(k in labels_txt for k in ("ethernet", "ipv4", "tcp", "network", "router", "switch", "layer")):
            if has_container:
                return "block_diagram"
            return "network_diagram"
        if has_container and len(shapes) >= 3:
            return "architecture_diagram" if len(connectors) >= 3 else "block_diagram"
        if has_circles >= 3 and len(connectors) >= 2:
            return "network_diagram"
        if len(shapes) >= 2 and has_arrows:
            return "box_and_arrow"
        if len(shapes) >= 2:
            return "block_diagram"
        return "technical_diagram"
