"""Qt models for the paged PDF library table."""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QInputDevice,
    QPainter,
    QPalette,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionHeader,
    QStyleOptionViewItem,
    QTreeView,
)

from ..pdf.catalog_page import TempSnapshotUnavailable
from ..pdf.classification import current_identity_proof, saved_identify_refusal
from ..pdf.registry import order_duplicate_groups
from ..pdf.search import parse_query, search_spans
from .library import (
    BASE_COLUMNS,
    ISO8601_TIMESTAMP_FORMAT,
    SAVED_AUTHOR_COUNT_TOOLTIP,
    SAVED_CITATION_COUNT_TOOLTIP,
    STALE_VERIFICATION_TOOLTIP,
    Column,
    FileQuery,
    ResolutionState,
    format_first_seen,
    format_mtime,
    resolution_state,
)

PAGE_SIZE = 500
# Green marks ADS links. Purple marks external identity or usable local metadata.
# Amber marks records that need identification or review.
RESOLUTION_COLORS = {
    ResolutionState.CHANGED: "#d97706",
    ResolutionState.ADS_LINKED: "#2e7d32",
    ResolutionState.IDENTIFIED_EXTERNAL: "#7b1fa2",
    ResolutionState.LOCAL_METADATA: "#7b1fa2",
    ResolutionState.UNRESOLVED: "#d97706",
}
COUNT_COLUMN_TOOLTIPS = {
    "author_count": SAVED_AUTHOR_COUNT_TOOLTIP,
    "citation_count": SAVED_CITATION_COUNT_TOOLTIP,
}
COLUMN_ALIGNMENT_FLAGS = {
    "left": Qt.AlignLeft,
    "center": Qt.AlignHCenter,
    "right": Qt.AlignRight,
}


def resolution_tooltip(record: dict[str, Any]) -> str:
    """Return the status-marker description for one record."""
    state = resolution_state(record)
    if state is ResolutionState.CHANGED:
        return STALE_VERIFICATION_TOOLTIP
    if state is ResolutionState.ADS_LINKED:
        return "ADS record linked"
    if state is ResolutionState.IDENTIFIED_EXTERNAL:
        proof = current_identity_proof(record)
        if proof is not None and proof.get("status") == "manual_confirmed":
            return "Manually identified. No ADS record linked."
        return "Identified by a verified PDF identifier. No ADS record linked."
    if state is ResolutionState.LOCAL_METADATA:
        return "Metadata available. Confirm the PDF identity. No ADS record linked."
    refusal = saved_identify_refusal(record)
    if refusal:
        return f"Needs identification. The last check refused a candidate: {refusal}"
    if record.get("bibcode"):
        return (
            "Bibcode present. ADS lookup is pending. "
            "Run Identify to check it in a batch. Existing metadata is retained."
        )
    return "Needs identification. Run Identify or use Update by ID."


class LibraryTableView(QTreeView):
    """Scroll horizontally in smaller steps for discrete wheels and while Shift is held.

    A click on a header icon emits `header_icon_clicked` instead of sorting.
    """

    header_icon_clicked = Signal(int)

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._shift_wheel_remainder = 0
        self._icon_press: int | None = None
        # True while a click or key press handles a row change.
        for widget in (
            self.header().viewport(),
            self.horizontalScrollBar(),
            self.verticalScrollBar(),
        ):
            widget.installEventFilter(self)

    @staticmethod
    def _is_precise(event: QWheelEvent) -> bool:
        """Return whether wheel input comes from a precise trackpad or touch device."""
        return (
            event.phase() != Qt.NoScrollPhase
            or event.source() == Qt.MouseEventSynthesizedBySystem
            or (
                sys.platform != "darwin"
                and bool(
                    event.pointingDevice().capabilities()
                    & QInputDevice.Capability.PixelScroll
                )
            )
        )

    def header_icon_rect(self, logical: int) -> QRect:
        """Return the header-viewport area of the icon of column `logical`.

        The area is empty when the column header has no icon.
        """
        model = self.model()
        header = self.header()
        if model is None or not 0 <= logical < header.count():
            return QRect()
        icon = model.headerData(logical, Qt.Horizontal, Qt.DecorationRole)
        if icon is None or header.isSectionHidden(logical):
            return QRect()
        option = QStyleOptionHeader()
        option.initFrom(header)
        option.rect = QRect(
            header.sectionViewportPosition(logical),
            0,
            header.sectionSize(logical),
            header.height(),
        )
        option.section = logical
        option.text = str(model.headerData(logical, Qt.Horizontal, Qt.DisplayRole))
        option.icon = icon
        style = header.style()
        label = style.subElementRect(QStyle.SubElement.SE_HeaderLabel, option, header)
        size = style.pixelMetric(QStyle.PixelMetric.PM_SmallIconSize, option, header)
        icon_rect = QRect(label.x(), label.center().y() - size // 2, size, size)
        # A small margin makes the icon easier to hit.
        return icon_rect.adjusted(-3, -3, 3, 3)

    def _header_icon_at(self, position: QPoint) -> int | None:
        logical = self.header().logicalIndexAt(position)
        rect = self.header_icon_rect(logical)
        return logical if rect.contains(position) else None

    def _header_icon_event(self, event: QEvent) -> bool:
        """Handle a click on a header icon. Return whether it was one."""
        kind = event.type()
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            if event.button() != Qt.LeftButton:
                return False
            self._icon_press = self._header_icon_at(event.position().toPoint())
            return self._icon_press is not None
        if self._icon_press is None:
            return False
        if kind == QEvent.MouseMove:
            # Do not start a column drag from the icon.
            return True
        if kind == QEvent.MouseButtonRelease:
            pressed, self._icon_press = self._icon_press, None
            if self._header_icon_at(event.position().toPoint()) == pressed:
                self.header_icon_clicked.emit(pressed)
            return True
        return False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Apply the same discrete horizontal speed over the header and scrollbars."""
        if watched is self.header().viewport() and self._header_icon_event(event):
            return True
        if event.type() == QEvent.Wheel:
            is_shift = bool(event.modifiers() & Qt.ShiftModifier)
            angle = event.angleDelta()
            is_discrete_horizontal = angle.x() != 0 and not self._is_precise(event)
            if is_shift or is_discrete_horizontal:
                self.wheelEvent(event)
                return True
        return super().eventFilter(watched, event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        """Use one tenth of a wheel page for discrete horizontal or Shift scrolling."""
        is_shift = bool(event.modifiers() & Qt.ShiftModifier)
        angle = event.angleDelta()
        precise = self._is_precise(event)
        is_discrete_horizontal = angle.x() != 0 and not precise
        if not is_shift and not is_discrete_horizontal:
            self._shift_wheel_remainder = 0
            super().wheelEvent(event)
            return
        if event.phase() == Qt.ScrollBegin:
            self._shift_wheel_remainder = 0
        pixels = event.pixelDelta()
        has_vertical = pixels.y() != 0 or angle.y() != 0
        if not is_shift and has_vertical:
            vertical_event = QWheelEvent(
                event.position(),
                event.globalPosition(),
                QPoint(0, pixels.y()),
                QPoint(0, angle.y()),
                event.buttons(),
                event.modifiers(),
                event.phase(),
                event.inverted(),
                event.source(),
                event.pointingDevice(),
            )
            super().wheelEvent(vertical_event)
        scrollbar = self.horizontalScrollBar()
        pixels = event.pixelDelta()
        angle = event.angleDelta()
        if is_shift:
            # Cocoa also supplies estimated pixel deltas for ordinary mouse wheels.
            if not pixels.isNull() and (precise or angle.isNull()):
                delta = pixels.x() if abs(pixels.x()) > abs(pixels.y()) else pixels.y()
                distance = delta * 120
            else:
                page = scrollbar.pageStep()
                delta = angle.x() if abs(angle.x()) > abs(angle.y()) else angle.y()
                distance = max(-120 * page, min(120 * page, delta * page))
        else:
            page = scrollbar.pageStep()
            distance = max(-120 * page, min(120 * page, angle.x() * page))
        if scrollbar.invertedControls():
            distance = -distance
        if (
            scrollbar.value() == scrollbar.minimum()
            and distance < 0
            or scrollbar.value() == scrollbar.maximum()
            and distance > 0
        ):
            self._shift_wheel_remainder = 0
            event.accept()
            return
        if distance * self._shift_wheel_remainder < 0:
            self._shift_wheel_remainder = 0
        scaled = distance + self._shift_wheel_remainder
        # 120 angle units per notch and a factor of ten keep subpixel sums exact.
        step = abs(scaled) // 1200
        if scaled < 0:
            step = -step
        self._shift_wheel_remainder = scaled - step * 1200
        before = scrollbar.value()
        scrollbar.setValue(before + step)
        if scrollbar.value() != before + step or event.phase() == Qt.ScrollEnd:
            self._shift_wheel_remainder = 0
        event.accept()

    def scrollTo(  # noqa: N802 - Qt override
        self,
        index: QModelIndex,
        hint: QAbstractItemView.ScrollHint = QAbstractItemView.EnsureVisible,
    ) -> None:
        """Scroll up or down to show the row of `index`, never sideways.

        The view selects whole rows, so the column of the current cell has no
        meaning for the user. Qt scrolls to the current cell after a click, a
        key press, or a restored selection. Without this rule, a click on a
        partly hidden column, or a library change with a selected PDF, moved
        the table to the first column. Only the user scrolls sideways.

        Qt receives a fully visible column of the same row, so it does not
        scroll sideways. A sideways scroll repaints the whole table. Without
        such a column, the horizontal position is set back after the scroll.
        """
        column = self._fully_visible_column()
        if index.isValid() and column is not None and column != index.column():
            index = index.siblingAtColumn(column)
        scrollbar = self.horizontalScrollBar()
        horizontal = scrollbar.value()
        super().scrollTo(index, hint)
        if scrollbar.value() != horizontal:
            scrollbar.setValue(horizontal)

    def selectAll(self) -> None:  # noqa: N802 - Qt override
        """Select every PDF of the current view, also rows not shown yet.

        Qt selects only loaded rows, and in a folder tree only rows inside
        open folders. The table loads its rows in pages, so Select All
        previously missed PDFs further down and PDFs in closed folders. An
        action on all selected PDFs then skipped them without notice.
        """
        model = self.model()
        selection_model = self.selectionModel()
        if (
            model is None
            or selection_model is None
            or self.selectionMode()
            in (
                QAbstractItemView.SelectionMode.NoSelection,
                QAbstractItemView.SelectionMode.SingleSelection,
            )
        ):
            super().selectAll()
            return
        source = getattr(model, "sourceModel", None)
        for target in (model, source() if callable(source) else None):
            while target is not None and target.canFetchMore(QModelIndex()):
                before = target.rowCount()
                target.fetchMore(QModelIndex())
                if target.rowCount() == before:
                    break
        selection = QItemSelection()
        parents = [QModelIndex()]
        last_column = max(0, model.columnCount() - 1)
        while parents:
            parent = parents.pop()
            rows = model.rowCount(parent)
            if not rows:
                continue
            selection.select(
                model.index(0, 0, parent), model.index(rows - 1, last_column, parent)
            )
            parents.extend(
                index
                for row in range(rows)
                if model.rowCount(index := model.index(row, 0, parent)) > 0
            )
        selection_model.select(
            selection,
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows,
        )

    def _fully_visible_column(self) -> int | None:
        """Return the leftmost logical column that the viewport shows whole."""
        header = self.header()
        width = self.viewport().width()
        for visual in range(header.count()):
            column = header.logicalIndex(visual)
            if header.isSectionHidden(column):
                continue
            left = header.sectionViewportPosition(column)
            if left >= 0 and left + header.sectionSize(column) <= width:
                return column
        return None


# Search fields that each table column displays. A field term highlights
# only in these columns.
COLUMN_SEARCH_FIELDS: dict[str, frozenset[str]] = {
    "title": frozenset({"title"}),
    "author": frozenset({"author", "first_author"}),
    "year": frozenset({"year"}),
    "pub": frozenset({"journal"}),
    "bibcode": frozenset({"bibcode"}),
    "arxiv": frozenset({"identifier"}),
    "filename": frozenset({"filename"}),
}
# Translucent marker color. The cell text stays readable below it.
HIGHLIGHT_COLOR = QColor(255, 204, 0, 120)


class SearchHighlight:
    """Hold the active search for highlighting matched text in table cells.

    A term with a field name highlights in the columns that display that
    field. A plain term highlights in the columns of the default fields, or
    in every text column when all fields are searched.
    """

    def __init__(self) -> None:
        self.enabled = True
        self.query = ""
        self.exact = False
        self.wildcards = False
        self.default_fields: tuple[str, ...] = ()
        self.column_keys: tuple[str, ...] = ()

    def column_key(self, column: int) -> str:
        """Return the key of a model column, or ``""`` when it is unknown."""
        return self.column_keys[column] if 0 <= column < len(self.column_keys) else ""

    def spans(self, column_key: str, text: str) -> list[tuple[int, int]]:
        """Return sorted, merged ``(start, end)`` spans to mark in `text`."""
        if not self.enabled or not text or not self.query.strip():
            return []
        shown = COLUMN_SEARCH_FIELDS.get(column_key)
        text_column = shown is not None or column_key.startswith("citation:")
        found: list[tuple[int, int]] = []
        for term in parse_query(self.query):
            if not term.text:
                continue
            if term.field is not None:
                applies = shown is not None and term.field in shown
            elif self.default_fields:
                applies = shown is not None and bool(shown & set(self.default_fields))
            else:
                applies = text_column
            if applies:
                found.extend(
                    search_spans(
                        text, term.text, exact=self.exact, wildcards=self.wildcards
                    )
                )
        merged: list[tuple[int, int]] = []
        for start, end in sorted(found):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((start, end))
        return merged


def paint_highlights(
    painter: QPainter,
    rect: Any,
    spans: Sequence[tuple[int, int]],
    advance: Any,
    visible: int,
    height: int,
) -> None:
    """Draw translucent marks behind the visible part of matched text.

    Parameters
    ----------
    painter : QPainter
        Painter of the cell.
    rect : QRect
        Rectangle of the cell text. Marks are clipped to it.
    spans : Sequence[tuple[int, int]]
        Character spans to mark.
    advance : Callable[[int], int]
        Return the x offset of a character index from the text start.
    visible : int
        Number of characters shown before an elision mark.
    height : int
        Font line height.
    """
    if not spans:
        return
    painter.save()
    painter.setClipRect(rect)
    painter.setPen(Qt.NoPen)
    painter.setBrush(HIGHLIGHT_COLOR)
    top = rect.center().y() - height // 2
    for start, end in spans:
        end = min(end, visible)
        if start >= end:
            continue
        left = advance(start)
        painter.drawRect(left, top, max(1, advance(end) - left), height)
    painter.restore()


class RowHeightDelegate(QStyledItemDelegate):
    """Apply an optional fixed height to table item geometry.

    When `highlight` is set, the delegate also marks matched search text.
    """

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._row_height: int | None = None
        self.highlight: SearchHighlight | None = None

    def initStyleOption(self, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Move a file row in a folder tree left, under its folder icon.

        A file row has no folding arrow, so its own indentation step is empty.
        The cell content starts there instead, so the file icon lines up with
        the folder icon above it. Folder rows keep their indentation.

        This applies only to a tree with library nodes. A tree of one library
        also has files at the top level. With the standard indentation, top-level
        files then line up with top-level folders, and folder contents stay one
        step to the right.
        """
        super().initStyleOption(option, index)
        view = option.widget
        model = index.model()
        if (
            isinstance(view, QTreeView)
            and view.rootIsDecorated()
            and index.column() == view.treePosition()
            and index.parent().isValid()
            and getattr(model, "node_kind", None) is not None
            and getattr(model, "root_nodes", False)
            and model.node_kind(index) == "file"
        ):
            option.rect = option.rect.adjusted(-view.indentation(), 0, 0, 0)

    def _text_spans(self, index: QModelIndex, text: str) -> list[tuple[int, int]]:
        """Return highlight spans for the displayed text of `index`."""
        if self.highlight is None:
            return []
        return self.highlight.spans(self.highlight.column_key(index.column()), text)

    def paint(
        self,
        painter: Any,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        """Paint the native item, then mark matched search text."""
        super().paint(painter, option, index)
        self._paint_native_highlights(painter, option, index)

    def _paint_native_highlights(
        self,
        painter: Any,
        option: QStyleOptionViewItem,
        index: QModelIndex,
        font: QFont | None = None,
    ) -> None:
        """Mark matches in text that the style drew in the standard way."""
        if self.highlight is None or not self.highlight.enabled:
            return
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        text = styled.text
        spans = self._text_spans(index, text)
        if not spans:
            return
        widget = styled.widget
        style = widget.style() if widget is not None else QApplication.style()
        text_rect = style.subElementRect(QStyle.SE_ItemViewItemText, styled, widget)
        # QCommonStyle draws item text inside this horizontal margin.
        margin = style.pixelMetric(QStyle.PM_FocusFrameHMargin, None, widget) + 1
        text_rect = text_rect.adjusted(margin, 0, -margin, 0)
        metrics = QFontMetrics(font if font is not None else styled.font)
        shown = metrics.elidedText(text, styled.textElideMode, text_rect.width())
        visible = len(text) if shown == text else max(0, len(shown) - 1)
        width = metrics.horizontalAdvance(shown)
        alignment = styled.displayAlignment
        if alignment & Qt.AlignRight:
            origin = text_rect.right() + 1 - width
        elif alignment & Qt.AlignHCenter:
            origin = text_rect.left() + (text_rect.width() - width) // 2
        else:
            origin = text_rect.left()
        paint_highlights(
            painter,
            text_rect,
            spans,
            lambda position: origin + metrics.horizontalAdvance(text[:position]),
            visible,
            metrics.height(),
        )

    def set_row_height(self, height: int | None) -> None:
        """Set the fixed table-row height and refresh delegate geometry."""
        self._row_height = height
        self.sizeHintChanged.emit(QModelIndex())

    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QSize:
        """Return the native size or the configured fixed row height."""
        size = super().sizeHint(option, index)
        if self._row_height is not None:
            size.setHeight(self._row_height)
        return size


class FirstAuthorDelegate(RowHeightDelegate):
    """Draw the first author's surname in bold without changing the model text."""

    @staticmethod
    def split_author(value: str) -> tuple[str, str]:
        """Split an ADS-style author name into surname and remaining text."""
        surname, separator, remainder = value.partition(",")
        return surname, f"{separator}{remainder}" if separator else ""

    def paint(
        self,
        painter: Any,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        """Paint only the surname in bold while retaining native row styling."""
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        surname, remainder = self.split_author(str(index.data(Qt.DisplayRole) or ""))
        styled.text = ""
        style = (
            styled.widget.style() if styled.widget is not None else QApplication.style()
        )
        style.drawControl(QStyle.CE_ItemViewItem, styled, painter, styled.widget)
        text_rect = style.subElementRect(
            QStyle.SE_ItemViewItemText, styled, styled.widget
        )
        painter.save()
        painter.setClipRect(text_rect)
        color_role = (
            QPalette.HighlightedText
            if styled.state & QStyle.State_Selected
            else QPalette.Text
        )
        painter.setPen(styled.palette.color(color_role))
        bold_font = QFont(styled.font)
        bold_font.setBold(True)
        painter.setFont(bold_font)
        offset = painter.fontMetrics().horizontalAdvance(surname)
        shift = 0
        alignment = index.data(Qt.TextAlignmentRole)
        if alignment is not None:
            flags = Qt.AlignmentFlag(alignment)
            text_width = offset + QFontMetrics(styled.font).horizontalAdvance(remainder)
            if flags & Qt.AlignRight:
                shift = text_rect.width() - text_width
            elif flags & Qt.AlignHCenter:
                shift = (text_rect.width() - text_width) // 2
        painter.drawText(
            text_rect.adjusted(shift, 0, 0, 0),
            Qt.AlignLeft | Qt.AlignVCenter,
            surname,
        )
        painter.setFont(styled.font)
        painter.drawText(
            text_rect.adjusted(shift + offset, 0, 0, 0),
            Qt.AlignLeft | Qt.AlignVCenter,
            remainder,
        )
        painter.restore()
        text = surname + remainder
        spans = self._text_spans(index, text)
        if spans:
            bold_metrics = QFontMetrics(bold_font)
            metrics = QFontMetrics(styled.font)
            origin = text_rect.left() + shift

            def advance(position: int) -> int:
                if position <= len(surname):
                    return origin + bold_metrics.horizontalAdvance(surname[:position])
                return (
                    origin
                    + offset
                    + metrics.horizontalAdvance(remainder[: position - len(surname)])
                )

            paint_highlights(
                painter, text_rect, spans, advance, len(text), metrics.height()
            )


class LinkDelegate(RowHeightDelegate):
    """Render external links as text or compact branded badges."""

    def __init__(self, brand: str, parent: Any = None) -> None:
        super().__init__(parent)
        self.brand = brand

    @staticmethod
    def requires_icon(text: str, available_width: int, font: QFont) -> bool:
        """Return whether the link text needs compact rendering."""
        if not text:
            return False
        return QFontMetrics(font).horizontalAdvance(text) > max(0, available_width - 12)

    def paint(
        self,
        painter: Any,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        """Paint a full link or a compact badge according to cell width."""
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        text = str(index.data(Qt.DisplayRole) or "")
        style = (
            styled.widget.style() if styled.widget is not None else QApplication.style()
        )
        if not self.requires_icon(text, styled.rect.width(), styled.font):
            styled.font.setUnderline(bool(text))
            style.drawControl(QStyle.CE_ItemViewItem, styled, painter, styled.widget)
            self._paint_native_highlights(painter, option, index, styled.font)
            return

        styled.text = ""
        style.drawControl(QStyle.CE_ItemViewItem, styled, painter, styled.widget)
        badge = styled.rect.adjusted(4, 3, -4, -3)
        if badge.width() <= 0 or badge.height() <= 0:
            return
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#4267a8" if self.brand == "ADS" else "#9d2d2d"))
        painter.drawRoundedRect(badge, 3, 3)
        text_color = (
            styled.palette.color(QPalette.HighlightedText)
            if styled.state & QStyle.State_Selected
            else QColor("white")
        )
        painter.setPen(text_color)
        badge_font = QFont(styled.font)
        badge_font.setBold(True)
        painter.setFont(badge_font)
        alignment = index.data(Qt.TextAlignmentRole)
        flags = Qt.AlignmentFlag(alignment) if alignment is not None else Qt.AlignCenter
        painter.drawText(badge, flags, self.brand)
        painter.restore()


class ResolutionDelegate(RowHeightDelegate):
    """Draw a compact marker for a record's ADS link or local-metadata state."""

    def paint(
        self,
        painter: Any,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        """Preserve native item styling, then draw the resolved-state marker."""
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        style = (
            styled.widget.style() if styled.widget is not None else QApplication.style()
        )
        style.drawControl(QStyle.CE_ItemViewItem, styled, painter, styled.widget)
        model = index.model()
        if hasattr(model, "record_for_index"):
            record = model.record_for_index(index)
        else:
            record = (
                model.record_at(index.row()) if hasattr(model, "record_at") else None
            )
        if not isinstance(record, dict):
            return
        marker_size = min(10, styled.rect.width() - 4, styled.rect.height() - 4)
        if marker_size <= 0:
            return
        marker = styled.rect.center()
        alignment = index.data(Qt.TextAlignmentRole)
        if alignment is not None:
            flags = Qt.AlignmentFlag(alignment)
            inner = styled.rect.adjusted(2, 2, -2, -2)
            if flags & Qt.AlignLeft:
                marker.setX(inner.left() + marker_size // 2)
            elif flags & Qt.AlignRight:
                marker.setX(inner.right() - (marker_size - 1 - marker_size // 2))
        state = resolution_state(record)
        if state is ResolutionState.CHANGED:
            half = marker_size / 2.0
            triangle = QPolygonF(
                [
                    QPointF(marker.x(), marker.y() - half),
                    QPointF(marker.x() + half, marker.y() + half),
                    QPointF(marker.x() - half, marker.y() + half),
                ]
            )
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#d97706"))
            painter.drawPolygon(triangle)
            painter.restore()
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(RESOLUTION_COLORS[state]))
        painter.drawEllipse(
            marker.x() - marker_size // 2,
            marker.y() - marker_size // 2,
            marker_size,
            marker_size,
        )
        painter.restore()


class FileTableModel(QAbstractTableModel):
    """Table model that pages one sorted snapshot of a ``PdfRegistry`` query."""

    query_failed = Signal(str)

    def __init__(
        self,
        registry: Any | None,
        query: FileQuery,
        columns: Sequence[Column] | Any = BASE_COLUMNS,
        parent: Any = None,
    ) -> None:
        if (
            parent is None
            and columns is not BASE_COLUMNS
            and not isinstance(columns, (list, tuple))
        ):
            parent = columns
            columns = BASE_COLUMNS
        super().__init__(parent)
        self._registry = registry
        self._query = query
        self._columns: tuple[Column, ...] = tuple(columns)
        self._snapshot: list[dict[str, Any]] = []
        self._page_snapshot: Any | None = None
        self._page_snapshot_closed_incomplete = False
        # The owning window closed. The view must not read more pages.
        self._closed = False
        # Records before search and sort, reused while the catalog is unchanged.
        self._natural: list[dict[str, Any]] = []
        self._natural_key: tuple[Any, ...] | None = None
        self._rows: list[dict[str, Any]] = []
        self._total = 0
        # Cell values by record identity, column, and role. Records do not
        # change while the model holds them, so the values stay valid until
        # a reload or a presentation change.
        self._cell_cache: dict[tuple[int, int, int], Any] = {}
        self._column_fonts: dict[str, QFont] = {}
        self._column_colors: dict[str, QColor] = {}
        self._column_alignments: dict[str, str] = {}
        # Header icon and tooltip of a column, such as the Filename path toggle.
        self._header_extras: dict[str, tuple[Any, str]] = {}
        self._timestamp_format = ISO8601_TIMESTAMP_FORMAT
        if registry is not None:
            self._reload()

    @property
    def total(self) -> int:
        """Return the total number of rows matching the current query."""
        return self._total

    @property
    def records(self) -> tuple[dict[str, Any], ...]:
        """Return every record of the current query, loaded or not, in order."""
        if self._page_snapshot_closed_incomplete:
            raise RuntimeError("Catalog snapshot was closed before all records loaded")
        while self._page_snapshot is not None and len(self._snapshot) < self._total:
            expected = min(PAGE_SIZE, self._total - len(self._snapshot))
            try:
                page = self._page_snapshot.fetch(len(self._snapshot), expected)
            except sqlite3.Error as exc:
                self._report_page_read_error(exc)
                raise
            if len(page) != expected:
                self._mark_page_snapshot_incomplete()
                raise RuntimeError(
                    "Catalog snapshot ended before its recorded row count"
                )
            self._snapshot.extend(page)
        self._close_page_snapshot()
        return tuple(self._snapshot)

    @property
    def columns(self) -> tuple[Column, ...]:
        """Return the active table column definitions."""
        return self._columns

    @property
    def query(self) -> FileQuery:
        """Return the active file query."""
        return self._query

    def set_columns(self, columns: Sequence[Column]) -> None:
        """Replace the active table columns and reload column layout.

        Parameters
        ----------
        columns : Sequence[Column]
            New sequence of column definitions.
        """
        normalized = tuple(columns)
        self.beginResetModel()
        self._columns = normalized
        self._cell_cache.clear()
        self.endResetModel()

    def set_registry(
        self, registry: Any | None, query: FileQuery | None = None
    ) -> None:
        """Replace the registry, and optionally the query, with one reload.

        Parameters
        ----------
        registry : object or None
            New registry, or `None` to empty the model.
        query : FileQuery, optional
            New query. If omitted, the current query is kept.
        """
        self._registry = registry
        if query is not None:
            self._query = query
        self._reload()

    def prepare_registry(
        self, registry: Any, query: FileQuery | None = None
    ) -> tuple[FileTableModel, list[str]]:
        """Load a candidate registry into a detached model.

        Parameters
        ----------
        registry
            Registry for the candidate view.
        query
            Query to prepare. The current query is used when omitted.

        Returns
        -------
        prepared : FileTableModel
            Detached model state for the candidate registry.
        errors : list of str
            Query failures emitted while the model loads.
        """
        prepared = FileTableModel(
            None,
            query or self._query,
            columns=self._columns,
        )
        prepared._column_fonts = self._column_fonts.copy()
        prepared._column_colors = self._column_colors.copy()
        prepared._column_alignments = self._column_alignments.copy()
        prepared._timestamp_format = self._timestamp_format
        errors: list[str] = []
        prepared.query_failed.connect(errors.append)
        try:
            prepared.set_registry(registry, query or self._query)
        except sqlite3.Error as exc:
            errors.append(str(exc))
        return prepared, errors

    def adopt_prepared(self, prepared: FileTableModel) -> None:
        """Replace this model's query state without another registry read.

        Parameters
        ----------
        prepared
            Detached model produced by `prepare_registry`.
        """
        old_page_snapshot = self._page_snapshot
        self.beginResetModel()
        self._registry = prepared._registry
        self._query = prepared._query
        self._snapshot = prepared._snapshot
        self._page_snapshot = prepared._page_snapshot
        self._page_snapshot_closed_incomplete = (
            prepared._page_snapshot_closed_incomplete
        )
        self._rows = prepared._rows
        self._total = prepared._total
        self._cell_cache = prepared._cell_cache
        self._natural = prepared._natural
        self._natural_key = prepared._natural_key
        prepared._registry = None
        prepared._page_snapshot = None
        prepared._snapshot = []
        prepared._rows = []
        prepared._total = 0
        prepared._natural = []
        prepared._natural_key = None
        self.endResetModel()
        if old_page_snapshot is not None:
            old_page_snapshot.close()

    def set_query(self, query: FileQuery) -> None:
        """Replace the query and reload the model."""
        self._query = query
        self._reload()

    def record_at(self, row: int) -> dict[str, Any] | None:
        """Return the loaded record at `row`, or `None` when unavailable."""
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def set_column_fonts(
        self,
        fonts: dict[str, QFont],
        colors: dict[str, QColor] | None = None,
    ) -> None:
        """Apply optional fixed-width fonts and text colors by column key."""
        self._column_fonts = fonts
        self._column_colors = colors or {}
        self._cell_cache.clear()
        self.layoutChanged.emit()

    def set_timestamp_format(self, timestamp_format: str) -> None:
        """Apply an ISO 8601 or custom ``strftime`` timestamp format."""
        self._timestamp_format = timestamp_format
        self._cell_cache.clear()
        self.layoutChanged.emit()

    def set_column_alignments(self, alignments: dict[str, str]) -> None:
        """Apply horizontal alignment overrides by column key."""
        self._column_alignments = dict(alignments)
        self._cell_cache.clear()
        if self.columnCount():
            self.headerDataChanged.emit(Qt.Horizontal, 0, self.columnCount() - 1)
            if self.rowCount():
                self.dataChanged.emit(
                    self.index(0, 0),
                    self.index(self.rowCount() - 1, self.columnCount() - 1),
                    [Qt.TextAlignmentRole],
                )

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        """Return the number of rows currently loaded into the model."""
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        """Return the number of visible columns."""
        return 0 if parent.isValid() else len(self._columns)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        """Return display and presentation data for `index`."""
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        if not (0 <= index.column() < len(self._columns)):
            return None
        record = self._rows[index.row()]
        key = (id(record), index.column(), int(role))
        try:
            return self._cell_cache[key]
        except KeyError:
            pass
        value = self._cell_data(record, self._columns[index.column()], role)
        self._cell_cache[key] = value
        return value

    def _cell_data(self, record: dict[str, Any], column: Column, role: int) -> Any:
        """Compute one cell value for `data`."""
        if role == Qt.TextAlignmentRole:
            alignment = COLUMN_ALIGNMENT_FLAGS.get(
                self._column_alignments.get(column.key)
            )
            if alignment is not None:
                return int(alignment | Qt.AlignVCenter)
        if column.key.startswith("citation:"):
            if role in (Qt.DisplayRole, Qt.ToolTipRole, Qt.AccessibleTextRole):
                return column.getter(record)
        if column.key == "status":
            if role == Qt.DisplayRole:
                return ""
            if role in (Qt.ToolTipRole, Qt.AccessibleTextRole):
                return resolution_tooltip(record)
        if column.key in COUNT_COLUMN_TOOLTIPS:
            if role == Qt.ToolTipRole:
                if column.getter(record):
                    return COUNT_COLUMN_TOOLTIPS[column.key]
                return "No count is saved for this record."
            if role == Qt.TextAlignmentRole:
                return int(Qt.AlignRight | Qt.AlignVCenter)
            if role == Qt.AccessibleTextRole:
                return f"{column.header}: {column.getter(record) or 'not saved'}"
        if role in (Qt.ToolTipRole, Qt.AccessibleTextRole) and column.key in {
            "bibcode",
            "arxiv",
        }:
            value = column.getter(record)
            if role == Qt.AccessibleTextRole:
                return value
            destination = "ADS" if column.key == "bibcode" else "arXiv"
            return f"Open in {destination}: {value}" if value else ""
        if role == Qt.DisplayRole:
            if column.key == "first_seen_at":
                return format_first_seen(record, self._timestamp_format)
            if column.key == "mtime_ns":
                return format_mtime(record, self._timestamp_format)
            return column.getter(record)
        if role == Qt.ToolTipRole and column.key == "title":
            metadata = record.get("metadata") or {}
            title = metadata.get("title") if isinstance(metadata, dict) else None
            if isinstance(title, list):
                return "\n".join(str(item) for item in title)
            return str(title or record.get("title") or "")
        if role == Qt.ForegroundRole:
            return self._column_colors.get(
                column.key,
                Qt.gray
                if resolution_state(record) is ResolutionState.UNRESOLVED
                else None,
            )
        if role == Qt.FontRole:
            return self._column_fonts.get(column.key)
        return None

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.DisplayRole,
    ) -> Any:
        """Return column headers."""
        if orientation != Qt.Horizontal or not 0 <= section < len(self._columns):
            return None
        if role == Qt.TextAlignmentRole:
            alignment = COLUMN_ALIGNMENT_FLAGS.get(
                self._column_alignments.get(self._columns[section].key)
            )
            return int(alignment | Qt.AlignVCenter) if alignment is not None else None
        extra = self._header_extras.get(self._columns[section].key)
        if role == Qt.DecorationRole:
            return extra[0] if extra is not None else None
        if role == Qt.ToolTipRole:
            if extra is not None:
                return extra[1]
            return COUNT_COLUMN_TOOLTIPS.get(self._columns[section].key)
        if role != Qt.DisplayRole:
            return None
        return self._columns[section].header

    def replace_column_text(self, columns: Sequence[Column]) -> None:
        """Change how columns show their text, and keep rows and selection.

        Parameters
        ----------
        columns : Sequence[Column]
            Columns with the same keys, in the same order, as now.
        """
        normalized = tuple(columns)
        if [column.key for column in normalized] != [
            column.key for column in self._columns
        ]:
            raise ValueError("Columns must keep their keys and order")
        self._columns = normalized
        self._cell_cache.clear()
        if not normalized:
            return
        self.headerDataChanged.emit(Qt.Horizontal, 0, len(normalized) - 1)
        if self._rows:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._rows) - 1, len(normalized) - 1),
            )

    def set_header_extra(self, key: str, icon: Any, tooltip: str) -> None:
        """Show `icon` and `tooltip` in the header of column `key`."""
        self._header_extras[key] = (icon, tooltip)
        if self._columns:
            self.headerDataChanged.emit(Qt.Horizontal, 0, len(self._columns) - 1)

    def canFetchMore(self, parent: QModelIndex = QModelIndex()) -> bool:
        """Return whether the snapshot holds rows not yet shown."""
        return (
            not parent.isValid()
            and not self._closed
            and not self._page_snapshot_closed_incomplete
            and len(self._rows) < self._total
        )

    def fetchMore(self, parent: QModelIndex = QModelIndex()) -> None:
        """Read and insert the next page from the frozen query result."""
        if parent.isValid() or not self.canFetchMore():
            return
        first = len(self._rows)
        expected = min(PAGE_SIZE, self._total - first)
        try:
            if self._page_snapshot is not None:
                rows = self._page_snapshot.fetch(first, PAGE_SIZE)
            else:
                rows = self._snapshot[first : first + PAGE_SIZE]
        except sqlite3.Error as exc:
            self._report_page_read_error(exc)
            return
        if len(rows) != expected:
            self._mark_page_snapshot_incomplete()
            self.query_failed.emit(
                "Library snapshot ended before all rows loaded. Reload the library."
            )
            return
        if self._page_snapshot is not None:
            self._snapshot.extend(rows)
        self.beginInsertRows(QModelIndex(), first, first + len(rows) - 1)
        self._rows.extend(rows)
        self.endInsertRows()
        if len(self._rows) >= self._total:
            self._close_page_snapshot()

    def sort(self, column: int, order: Qt.SortOrder = Qt.AscendingOrder) -> None:
        """Re-query SQLite using the selected sortable column.

        Qt asks for the current order again when a view gets a new model.
        The rows already have that order, so the model does not reload them.
        """
        if not 0 <= column < len(self._columns):
            return
        target_column = self._columns[column]
        if not target_column.sortable:
            return
        descending = order == Qt.DescendingOrder
        if (
            self._query.order_by == target_column.key
            and self._query.descending == descending
        ):
            return
        self.set_query(
            replace(self._query, order_by=target_column.key, descending=descending)
        )

    def _reload(self) -> None:
        """Reset rows and acquire a snapshot for the current query.

        Supported sorts copy raw rows into a TEMP snapshot and hydrate pages as
        needed. Other queries keep their full result in memory. A failed query
        leaves the model empty instead of showing rows from the previous query.
        """
        self.beginResetModel()
        try:
            self._close_page_snapshot()
            self._page_snapshot_closed_incomplete = False
            self._cell_cache.clear()
            self._snapshot = []
            self._rows = []
            self._total = 0
            if self._registry is not None:
                if self._can_use_page_snapshot():
                    try:
                        self._page_snapshot = self._registry.open_page_snapshot(
                            order_by=self._query.order_by,
                            descending=self._query.descending,
                            secondary_order_by=self._query.secondary_order_by,
                            tertiary_order_by=self._query.tertiary_order_by,
                        )
                        self._total = self._page_snapshot.total
                        expected = min(PAGE_SIZE, self._total)
                        first_page = self._page_snapshot.fetch(0, expected)
                        if len(first_page) != expected:
                            self._mark_page_snapshot_incomplete()
                            self._snapshot = []
                            self._rows = []
                            self.query_failed.emit(
                                "Library snapshot ended before all rows loaded. Reload the library."
                            )
                        else:
                            self._snapshot = first_page
                            self._rows = list(first_page)
                        if not self._total and self._page_snapshot is not None:
                            self._close_page_snapshot()
                    except TempSnapshotUnavailable:
                        self._close_page_snapshot()
                        if not bool(
                            getattr(
                                getattr(self._registry, "_connection", None),
                                "in_transaction",
                                False,
                            )
                        ):
                            snapshot = self._query_snapshot()
                            if snapshot is not None:
                                self._snapshot = snapshot
                                self._total = len(snapshot)
                                self._rows = snapshot[:PAGE_SIZE]
                        else:
                            self.query_failed.emit(
                                "Could not create a catalog snapshot during a write. Reload the library."
                            )
                    except sqlite3.Error as exc:
                        self._mark_page_snapshot_incomplete()
                        self._total = 0
                        self._snapshot = []
                        self._rows = []
                        self._report_page_read_error(exc)
                else:
                    snapshot = self._query_snapshot()
                    if snapshot is not None:
                        self._snapshot = snapshot
                        self._total = len(snapshot)
                        self._rows = snapshot[:PAGE_SIZE]
        finally:
            self.endResetModel()

    def _can_use_page_snapshot(self) -> bool:
        """Return whether this is a supported unfiltered single-root query."""
        connection = getattr(self._registry, "_connection", None)
        return (
            self._query.view.value == "all"
            and not self._query.search
            and not bool(getattr(connection, "in_transaction", False))
            and callable(getattr(self._registry, "open_page_snapshot", None))
            and all(
                key in {"first_seen_at", "relative_path", "size_bytes", "mtime_ns"}
                for key in (
                    self._query.order_by,
                    self._query.secondary_order_by,
                    self._query.tertiary_order_by,
                )
                if key is not None
            )
        )

    def _close_page_snapshot(self) -> None:
        """Release the read-only connection and its TEMP snapshot, if open."""
        snapshot = self._page_snapshot
        self._page_snapshot = None
        if snapshot is not None:
            snapshot.close()

    def _mark_page_snapshot_incomplete(self) -> None:
        """Stop paging when the frozen row count and stored rows disagree."""
        self._page_snapshot_closed_incomplete = True
        self._close_page_snapshot()

    def _report_page_read_error(self, exc: sqlite3.Error) -> None:
        """Stop paging and report a SQLite error from a frozen page read."""
        self._mark_page_snapshot_incomplete()
        message = str(exc)
        lowered = message.casefold()
        if "locked" in lowered or "busy" in lowered:
            self.query_failed.emit("Library is busy; try again in a moment.")
        else:
            self.query_failed.emit(
                f"Could not read the library snapshot: {message}. Reload the library."
            )

    def close(self) -> None:
        """Release the catalog snapshot when the owning window closes.

        The view can still ask for more rows while the window closes. After
        this call the model has no more rows to load, so it does not insert
        rows whose display reads closed catalogs.
        """
        self._closed = True
        if (
            not self._page_snapshot_closed_incomplete
            and self._page_snapshot is not None
            and len(self._snapshot) < self._total
        ):
            self._page_snapshot_closed_incomplete = True
        self._close_page_snapshot()

    def _query_snapshot(self) -> list[dict[str, Any]] | None:
        try:
            snapshot = self._cached_snapshot()
            if snapshot is not None:
                return snapshot
            return self._registry.query_files(
                **self._query.to_filters(),
                order_by=self._query.order_by,
                descending=self._query.descending,
                secondary_order_by=self._query.secondary_order_by,
                tertiary_order_by=self._query.tertiary_order_by,
            )
        except sqlite3.OperationalError as exc:
            self._report_query_error(exc)
            return None

    def _cached_snapshot(self) -> list[dict[str, Any]] | None:
        """Search and sort reused records while the catalog is unchanged.

        The result equals ``query_files`` for the same query. Records keep
        catalog order before the sort, so equal sort values keep the same
        order as a new query. Returns `None` when the registry cannot supply
        a change token, natural order, search keys, and sorting.
        """
        registry = self._registry
        if not all(
            callable(getattr(registry, name, None))
            for name in (
                "change_token",
                "query_records",
                "search_location_keys",
                "sort_records",
            )
        ):
            return None
        filters = self._query.to_filters()
        search = filters.pop("search", None)
        exact = bool(filters.pop("search_exact", False))
        wildcards = bool(filters.pop("search_wildcards", False))
        fields = tuple(filters.pop("search_fields", ()))
        if search and filters.get("duplicates_only"):
            # Duplicates are counted among the search results, not before.
            return None
        token = registry.change_token()
        key = (token, tuple(sorted(filters.items())))
        if key != self._natural_key:
            self._natural_key = None
            self._natural = registry.query_records(**filters)
            # The token from before the query makes a concurrent write miss.
            self._natural_key = key
        records = list(self._natural)
        if search:
            keys = registry.search_location_keys(
                search, exact=exact, wildcards=wildcards, fields=fields
            )
            records = [
                record
                for record in records
                if (str(record.get("root") or ""), record.get("location_id")) in keys
            ]
        registry.sort_records(
            records,
            order_by=self._query.order_by,
            descending=self._query.descending,
            secondary_order_by=self._query.secondary_order_by,
            tertiary_order_by=self._query.tertiary_order_by,
        )
        if filters.get("duplicates_only"):
            order_duplicate_groups(records)
        return records

    def _report_query_error(self, exc: sqlite3.OperationalError) -> None:
        """Surface a transient registry lock without propagating through Qt."""
        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
            self.query_failed.emit("Library is busy; try again in a moment.")
            return
        raise exc
