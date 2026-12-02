"""Visual editing and local recognition tests for ROI profiles."""

from pathlib import Path

import numpy as np
from PySide6.QtCore import QSignalBlocker, QThread, Qt, Signal, Slot
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)
from yaml import YAMLError

from .gui_monitor import PreviewLayout
from .ocr import TraditionalChineseOCR
from .preview_canvas import PreviewCanvas
from .roi_config import RoiDocument
from .vision import Region, Settings, Vision


_CONFIG_ERRORS = (OSError, UnicodeError, ValueError, YAMLError)


class RecognitionTest(QThread):
    def __init__(self, image: QImage, region: Region, parent=None):
        super().__init__(parent)
        self.image = image
        self.region = region
        self.result = "辨識測試失敗。請檢查樣本、區域和本機 OCR。"

    def run(self) -> None:
        try:
            image = self.image.convertToFormat(QImage.Format.Format_BGR888)
            pixels = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(image.height(), image.bytesPerLine())
            bgr = pixels[:, : image.width() * 3].reshape(image.height(), image.width(), 3)
            recognize = TraditionalChineseOCR() if self.region.ocr else lambda _: ()
            observation, = Vision(Settings((self.region,)), recognize).analyze(bgr, 0)
            results = [f"{hit.text}  ·  {hit.confidence:.1%}" for hit in observation.text]
            results.extend(f"模板 {hit.name}  ·  {hit.confidence:.1%}" for hit in observation.templates)
            self.result = "\n".join(results) or "沒有符合門檻的文字或模板。"
        except Exception:
            # The sample and OCR exceptions stay out of application logs.
            pass


class RoiEditor(QDialog):
    saved = Signal(str)

    def __init__(self, path: Path | None, states: Path | None, reference: PreviewLayout | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ROI 編輯")
        self.resize(730, 650)
        self._states = states
        self._document = RoiDocument()
        self._selected: str | None = None
        self._dirty = self._modified = self._closing = False
        self._test: RecognitionTest | None = None

        self.canvas = PreviewCanvas("載入已清理的畫面，然後拖曳框選 ROI。", editable=True)
        self.canvas.set_source(reference)
        self.source_label = QLabel("公開版面參考 · 可框選，辨識測試需載入樣本" if reference else "尚未載入畫面")
        self.profile_label = QLabel()
        self.profile_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.regions = QComboBox()
        self.regions.currentIndexChanged.connect(self._select_region)
        self.name = QLineEdit()
        self.name.setPlaceholderText("例如 server_status")
        self.confidence = QDoubleSpinBox(minimum=0, maximum=100, decimals=4, value=80, singleStep=1, suffix=" %")
        self.bounds = QLabel()
        self.name.textChanged.connect(self._fields_changed)
        self.confidence.valueChanged.connect(self._fields_changed)
        self.canvas.selection_changed.connect(self._fields_changed)
        self.result = QPlainTextEdit(readOnly=True)
        self.result.setPlaceholderText("辨識測試結果")
        self.result.setFixedHeight(74)
        self.test_button = QPushButton("測試辨識")
        self.test_button.clicked.connect(self._test_recognition)
        self._build_layout()
        self._refresh_regions(None)
        if path is not None:
            self._load_profile(path)

    def _build_layout(self) -> None:
        layout = QVBoxLayout(self)
        self.editor = QWidget()
        body = QVBoxLayout(self.editor)
        body.setContentsMargins(0, 0, 0, 0)
        for text, summary, action in (("載入設定", self.profile_label, self._open_profile),
                                      ("載入已清理圖片", self.source_label, self._open_image)):
            row = QHBoxLayout()
            button = QPushButton(text)
            button.clicked.connect(action)
            row.addWidget(button)
            row.addWidget(summary, 1)
            body.addLayout(row)
        body.addWidget(self.canvas, 1)
        form = QFormLayout()
        form.addRow("區域", self.regions)
        form.addRow("名稱", self.name)
        form.addRow("OCR 信心門檻", self.confidence)
        form.addRow("相對座標 x、y、寬、高", self.bounds)
        body.addLayout(form)
        actions = QHBoxLayout()
        apply = QPushButton("套用區域")
        apply.clicked.connect(self._apply_region)
        save = QPushButton("儲存 YAML")
        save.clicked.connect(self._save_profile)
        for button in (apply, self.test_button, save):
            actions.addWidget(button)
        actions.addStretch()
        body.addLayout(actions)
        layout.addWidget(self.editor, 1)
        layout.addWidget(self.result)
        layout.addWidget(self.status)

    def _refresh_regions(self, selected: str | None) -> None:
        with QSignalBlocker(self.regions):
            self.regions.clear()
            self.regions.addItem("新增區域", None)
            for name in self._document.names:
                self.regions.addItem(name, name)
            self.regions.setCurrentIndex(self.regions.findData(selected))
        self._show_region(selected)

    def _show_region(self, selected: str | None) -> None:
        self._selected = selected
        region = self._document.region(selected) if selected else None
        self.name.setText(region.name if region else "")
        self.confidence.setValue(region.min_confidence * 100 if region else 80)
        self.canvas.set_selection(region.bounds if region else None)
        self._update_fields()
        self._dirty = False
        self.profile_label.setText(str(self._document.path) if self._document.path else "尚未儲存的設定")

    def _discard(self, message: str) -> bool:
        return QMessageBox.question(self, "尚未儲存", message, QMessageBox.StandardButton.Discard |
                                    QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel
                                    ) == QMessageBox.StandardButton.Discard

    @Slot()
    def _select_region(self) -> None:
        if self._dirty and not self._discard("要捨棄目前尚未套用的區域修改嗎？"):
            with QSignalBlocker(self.regions):
                self.regions.setCurrentIndex(self.regions.findData(self._selected))
            return
        self._show_region(self.regions.currentData())
        self.status.clear()

    @Slot()
    def _fields_changed(self) -> None:
        self._dirty = True
        self._update_fields()

    def _update_fields(self) -> None:
        bounds = self.canvas.selection
        self.bounds.setText("、".join(f"{item:.4f}" for item in bounds) if bounds else "請在畫面上框選")
        self.result.clear()
        self.test_button.setEnabled(isinstance(self.canvas.source, QImage) and bounds is not None)

    def _load_profile(self, path: Path) -> None:
        try:
            self._document = RoiDocument(path)
        except _CONFIG_ERRORS:
            self.status.setText("無法載入 ROI 設定。請檢查 YAML 與模板路徑，或建立新設定。")
            return
        self._refresh_regions(self._document.names[0])
        self._modified = False
        self.status.setText("已載入 ROI 設定。")

    @Slot()
    def _open_profile(self) -> None:
        if (self._dirty or self._modified) and not self._discard("要捨棄目前尚未儲存的 ROI 修改嗎？"):
            return
        selected, _ = QFileDialog.getOpenFileName(self, "載入 ROI 設定", str(self._document.directory), "YAML (*.yaml *.yml)")
        if selected:
            self._load_profile(Path(selected))

    @Slot()
    def _open_image(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(self, "選擇已清理的客戶區圖片", "", "圖片 (*.png *.jpg *.jpeg *.bmp)")
        if not selected:
            return
        confirmed = QMessageBox.question(self, "確認圖片已清理", "請確認圖片只含客戶區，且已遮蔽帳號、密碼、驗證碼等敏感資訊。",
                                         QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                         QMessageBox.StandardButton.Cancel)
        if confirmed == QMessageBox.StandardButton.Yes:
            self._load_image(Path(selected))

    def _load_image(self, path: Path) -> None:
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        size = reader.size()
        if not size.isValid() or size.width() * size.height() > 16_000_000:
            self.status.setText("圖片無法讀取，或大小超過 1,600 萬像素。")
            return
        image = reader.read()
        if image.isNull():
            self.status.setText("無法讀取圖片。")
            return
        self.canvas.set_source(image)
        self.source_label.setText(f"本機樣本 · {image.width()} × {image.height()} px")
        self.status.setText("拖曳框選區域後，可測試辨識或套用修改。")
        self._update_fields()

    def _parameters(self) -> tuple[str, tuple[float, ...], float]:
        name = self.name.text().strip()
        if not name or self.canvas.selection is None:
            raise ValueError("ROI requires a name and selection")
        return name, self.canvas.selection, self.confidence.value() / 100

    @Slot()
    def _apply_region(self) -> bool:
        try:
            name, bounds, confidence = self._parameters()
            self._document.update(self._selected, name, bounds, confidence)
        except _CONFIG_ERRORS:
            self.status.setText("請確認區域名稱唯一、框選有效，且模板檔可讀取。")
            return False
        self._modified = True
        self._refresh_regions(name)
        self.status.setText("已套用區域，請儲存 YAML 以保留修改。")
        return True

    @Slot()
    def _save_profile(self) -> None:
        if self._dirty and not self._apply_region():
            return
        if not self._document.names:
            self.status.setText("請先新增至少一個 ROI。")
            return
        suggested = self._document.path
        if suggested is None or suggested.name.endswith(".example.yaml"):
            suggested = self._document.directory / "roi.local.yaml"
        dialog = QFileDialog(self, "儲存 ROI 設定", str(suggested.parent), "YAML (*.yaml *.yml)")
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setDefaultSuffix("yaml")
        dialog.selectFile(suggested.name)
        if dialog.exec():
            path = Path(dialog.selectedFiles()[0])
            if path.suffix.lower() in (".yaml", ".yml"):
                self._write_profile(path)
            else:
                self.status.setText("請使用 .yaml 或 .yml 副檔名。")

    def _write_profile(self, path: Path) -> None:
        try:
            self._document.save(path, self._states)
        except _CONFIG_ERRORS:
            self.status.setText("儲存失敗。請檢查目的地、模板和狀態規則中的 ROI 名稱。")
            return
        self._modified = False
        saved = str(self._document.path)
        self.profile_label.setText(saved)
        self.status.setText("已儲存 ROI 設定，下次啟動監測時載入。")
        self.saved.emit(saved)

    @Slot()
    def _test_recognition(self) -> None:
        image = self.canvas.source
        if not isinstance(image, QImage):
            return
        try:
            _, region = self._document.draft(self._selected, *self._parameters())
        except _CONFIG_ERRORS:
            self.status.setText("請確認區域名稱、框選範圍及模板。")
            return
        self.result.clear()
        self.status.setText("正在辨識本機樣本…")
        self.editor.setEnabled(False)
        self._test = RecognitionTest(image, region, self)
        self._test.finished.connect(self._finish_test)
        self._test.start()

    @Slot()
    def _finish_test(self) -> None:
        self.editor.setEnabled(True)
        self.status.clear()
        test = self._test
        self._test = None
        if not self._closing:
            self.result.setPlainText(test.result)
        test.deleteLater()
        if self._closing:
            self._closing = False
            self.reject()

    def reject(self) -> None:
        if self._test is not None:
            self._closing = True
            self.result.clear()
            self.status.setText("辨識結束後關閉。")
            return
        if (self._dirty or self._modified) and not self._discard("要捨棄尚未儲存的 ROI 修改嗎？"):
            return
        super().reject()
