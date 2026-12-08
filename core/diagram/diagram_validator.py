"""Quality validation checks for detected and reconstructed diagrams."""

from __future__ import annotations

from core.diagram.diagram_models import DetectedDiagram, DiagramValidationIssue


class DiagramValidator:
    """Validates diagram structure, connectivity, labels, shape integrity, and bounds."""

    def validate(self, diagram: DetectedDiagram) -> tuple[list[DiagramValidationIssue], float]:
        issues: list[DiagramValidationIssue] = []
        shapes = diagram.active_shapes()
        connectors = diagram.active_connectors()
        labels = diagram.active_labels()

        # 1. Missing components check
        if not shapes and not connectors:
            issues.append(
                DiagramValidationIssue(
                    severity="ERROR",
                    code="MISSING_COMPONENTS",
                    message="No shapes or connecting lines detected in diagram region.",
                )
            )
            return issues, 0.1

        # 2. Disconnected connectors check
        disconnected = [c for c in connectors if c.source_shape_id is None and c.target_shape_id is None]
        if disconnected:
            issues.append(
                DiagramValidationIssue(
                    severity="WARNING",
                    code="DISCONNECTED_CONNECTORS",
                    message=f"{len(disconnected)} connector(s) are not anchored to any detected shape.",
                )
            )

        # 3. Missing arrowheads check for flowcharts / box-and-arrow diagrams
        if diagram.diagram_type in {"flowchart", "box_and_arrow", "process_diagram"}:
            plain_lines = [c for c in connectors if c.kind == "line"]
            if connectors and len(plain_lines) == len(connectors):
                issues.append(
                    DiagramValidationIssue(
                        severity="INFO",
                        code="NO_ARROWHEADS_DETECTED",
                        message="Connectors have no detected arrowheads; verify directionality in Diagram Editor if needed.",
                    )
                )

        # 4. Overlapping labels check
        for i in range(len(labels)):
            for j in range(i + 1, len(labels)):
                if labels[i].bbox.intersects(labels[j].bbox):
                    issues.append(
                        DiagramValidationIssue(
                            severity="WARNING",
                            code="OVERLAPPING_LABELS",
                            message=f"Labels '{labels[i].text[:20]}' and '{labels[j].text[:20]}' overlap.",
                        )
                    )
                    break

        # 5. Distorted shapes & out-of-bounds geometry
        for sh in shapes:
            b = sh.bbox
            if b.x0 < -0.02 or b.y0 < -0.02 or b.x1 > 1.02 or b.y1 > 1.02:
                issues.append(
                    DiagramValidationIssue(
                        severity="ERROR",
                        code="OUT_OF_BOUNDS_SHAPE",
                        message=f"Shape '{sh.id}' extends outside diagram boundaries.",
                    )
                )
            if b.width < 0.01 or b.height < 0.01:
                issues.append(
                    DiagramValidationIssue(
                        severity="WARNING",
                        code="DISTORTED_SHAPE",
                        message=f"Shape '{sh.id}' has near-zero width or height.",
                    )
                )

        # 6. Reading order sanity check (shapes sorted top-to-bottom, left-to-right)
        if len(shapes) >= 2:
            y_positions = [s.bbox.y0 for s in shapes]
            if any(y_positions[k] > y_positions[k + 1] + 0.15 for k in range(len(y_positions) - 1)):
                issues.append(
                    DiagramValidationIssue(
                        severity="INFO",
                        code="READING_ORDER_REVIEW",
                        message="Multi-row shapes detected; verify reading order in Diagram Editor.",
                    )
                )

        # 7. Unrecognized text / OCR unavailable check
        placeholders = [l for l in labels if l.source == "manual_placeholder"]
        if placeholders:
            issues.append(
                DiagramValidationIssue(
                    severity="WARNING",
                    code="UNRECOGNIZED_TEXT",
                    message=(
                        f"{len(placeholders)} label region(s) could not be OCR-read "
                        f"({'OCR unavailable' if not diagram.ocr_available else 'low OCR clarity'}). "
                        "Edit labels in Diagram Editor before plotting."
                    ),
                )
            )

        # Adjust confidence cleanly
        penalty = 0.0
        for iss in issues:
            if iss.severity == "ERROR":
                penalty += 0.25
            elif iss.severity == "WARNING":
                penalty += 0.06
        final_conf = round(max(0.15, min(0.98, diagram.confidence - penalty)), 3)
        return issues, final_conf
