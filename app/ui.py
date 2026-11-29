"""智能垃圾分拣上位机界面。

界面只负责展示和投递请求：所有 IO、推理与通信都在 ``SortingWorker`` 线程里完成，
避免打开视频或等待下位机响应时卡住重绘。
"""

import datetime
import html
from pathlib import Path
from typing import Dict

from PyQt5 import QtCore, QtGui, QtWidgets

from .detectors import Detection
from .protocol import WASTE_NAMES, WasteType
from .worker import SortingWorker


WASTE_COLORS = {
    WasteType.RECYCLABLE: "#1e88e5",
    WasteType.KITCHEN: "#2e9e5b",
    WasteType.HAZARDOUS: "#e03131",
    WasteType.OTHER: "#6b7280",
}

STATE_TONES = {
    "等待启动": ("#eef2f7", "#42526e"),
    "等待识别": ("#eef2f7", "#42526e"),
    "等待下位机确认": ("#fff4e0", "#8a5b00"),
    "下位机执行中": ("#e7f0ff", "#1d4ed8"),
    "等待物体离开": ("#eef2f7", "#475569"),
    "压缩中": ("#f3e8ff", "#6b21a8"),
    "已暂停": ("#f1f3f5", "#6b7280"),
    "视频播放完成": ("#e8f5e9", "#2e7d32"),
    "通信异常": ("#fdecec", "#b91c1c"),
    "运行异常": ("#fdecec", "#b91c1c"),
}

STYLE_SHEET = """
QMainWindow { background: #eef1f6; }
QWidget {
    font-family: "Microsoft YaHei", "Segoe UI", "PingFang SC";
    font-size: 13px;
    color: #1f2937;
}
QFrame#card {
    background: #ffffff;
    border: 1px solid #e3e9f2;
    border-radius: 12px;
}
QFrame#controlBar {
    background: #ffffff;
    border: 1px solid #e3e9f2;
    border-radius: 12px;
}
QLabel#titleLabel { font-size: 22px; font-weight: 700; color: #0f172a; }
QLabel#subtitleLabel { font-size: 12px; color: #7b8794; }
QLabel#cardTitle { font-size: 13px; font-weight: 700; color: #334155; }
QLabel#fieldLabel { color: #7b8794; }
QLabel#fieldValue { font-size: 15px; font-weight: 600; color: #0f172a; }
QLabel#countValue { font-size: 25px; font-weight: 700; color: #0f172a; }
QLabel#totalValue { font-size: 20px; font-weight: 700; color: #2f6fed; }
QLabel#cameraCanvas {
    background: #0f172a;
    color: #8fa4c0;
    border-radius: 10px;
    font-size: 14px;
}
QPushButton {
    background: #ffffff;
    border: 1px solid #d3dbe6;
    border-radius: 8px;
    padding: 8px 18px;
}
QPushButton:hover { background: #f5f8ff; border-color: #9db4d8; }
QPushButton:pressed { background: #e8f0ff; }
QPushButton#primaryButton {
    background: #2f6fed;
    color: #ffffff;
    border: none;
    font-weight: 600;
}
QPushButton#primaryButton:hover { background: #245cd0; }
QPushButton#primaryButton:pressed { background: #1d4bb0; }
QPushButton#ghostButton { color: #b91c1c; border-color: #f0d0d0; }
QPushButton#ghostButton:hover { background: #fdf2f2; }
QTextEdit#logView {
    background: #0f172a;
    color: #d7e3f4;
    border: none;
    border-radius: 8px;
    font-family: Consolas, "Courier New", monospace;
    font-size: 12px;
    padding: 6px;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #33415c;
    border-radius: 5px;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QSplitter::handle { background: transparent; width: 10px; }
QSlider::groove:horizontal {
    height: 4px;
    background: #e3e9f2;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: #2f6fed;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    width: 12px;
    margin: -5px 0;
    border-radius: 6px;
    background: #ffffff;
    border: 2px solid #2f6fed;
}
QSlider::handle:horizontal:disabled { border-color: #c8d1de; }
QSlider::groove:horizontal:disabled { background: #f0f3f8; }
"""


def _pill_qss(background: str, foreground: str) -> str:
    """生成状态胶囊样式：浅底深字，圆角。"""
    return (
        "background: {bg}; color: {fg}; border-radius: 11px;"
        " padding: 3px 14px; font-weight: 600;"
    ).format(bg=background, fg=foreground)


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, worker: SortingWorker, auto_start: bool = False) -> None:
        super().__init__()
        self.worker = worker
        self._processing = False
        self.count_labels = {}  # type: Dict[str, QtWidgets.QLabel]
        self.bin_labels = {}  # type: Dict[str, QtWidgets.QLabel]
        self._build_ui()
        self._connect_signals()
        self._auto_start = auto_start
        QtCore.QTimer.singleShot(50, self._initialize_worker)

    @QtCore.pyqtSlot()
    def _initialize_worker(self) -> None:
        try:
            self.worker.prepare_model()
        except Exception as exc:
            self.model_label.setText("加载失败")
            self.update_state("运行异常")
            self.append_log("YOLO 模型加载失败：{}".format(exc))
            self.start_button.setEnabled(False)
            return
        self.worker.start()
        if self._auto_start:
            QtCore.QTimer.singleShot(500, self.toggle_processing)

    # ------------------------------------------------------------------ 布局

    def _card(self, title: str):
        """返回一个白底圆角卡片及其纵向布局。"""
        card = QtWidgets.QFrame()
        card.setObjectName("card")
        layout = QtWidgets.QVBoxLayout(card)
        layout.setContentsMargins(16, 13, 16, 15)
        layout.setSpacing(10)
        if title:
            label = QtWidgets.QLabel(title)
            label.setObjectName("cardTitle")
            layout.addWidget(label)
        return card, layout

    def _build_ui(self) -> None:
        self.setWindowTitle("智能垃圾分拣系统 · 上位机")
        self.resize(1360, 860)
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)

        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        root.addLayout(self._build_header())

        splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_vision_panel())
        splitter.addWidget(self._build_side_panel())
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([900, 440])
        root.addWidget(splitter, 1)

        root.addWidget(self._build_controls())

        self.setStyleSheet(STYLE_SHEET)

    def _build_header(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(10)

        titles = QtWidgets.QVBoxLayout()
        titles.setSpacing(2)
        title = QtWidgets.QLabel("智能垃圾分拣上位机")
        title.setObjectName("titleLabel")
        subtitle = QtWidgets.QLabel("YOLO 检测 · TCP 协议通信 · 下位机确认后计数")
        subtitle.setObjectName("subtitleLabel")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        row.addLayout(titles)
        row.addStretch(1)

        self.state_label = QtWidgets.QLabel("等待启动")
        self.state_label.setAlignment(QtCore.Qt.AlignCenter)
        self.state_label.setMinimumWidth(132)
        self.state_label.setStyleSheet(_pill_qss(*STATE_TONES["等待启动"]))

        self.connection_label = QtWidgets.QLabel("未连接")
        self.connection_label.setAlignment(QtCore.Qt.AlignCenter)
        self.connection_label.setMinimumWidth(92)
        self.connection_label.setStyleSheet(_pill_qss("#fdecec", "#b91c1c"))

        self.fps_label = QtWidgets.QLabel("0")
        self.fps_label.setObjectName("fieldValue")
        self.fps_label.setMinimumWidth(36)
        self.fps_label.setAlignment(QtCore.Qt.AlignCenter)

        for caption, widget in (
            ("系统状态", self.state_label),
            ("下位机", self.connection_label),
            ("帧率", self.fps_label),
        ):
            label = QtWidgets.QLabel(caption)
            label.setObjectName("fieldLabel")
            row.addWidget(label)
            row.addWidget(widget)
            row.addSpacing(8)
        return row

    def _build_vision_panel(self) -> QtWidgets.QWidget:
        card, layout = self._card("目标检测画面")

        self.camera_label = QtWidgets.QLabel("导入视频或打开摄像头，然后点击「开始识别」")
        self.camera_label.setObjectName("cameraCanvas")
        self.camera_label.setAlignment(QtCore.Qt.AlignCenter)
        self.camera_label.setMinimumSize(760, 470)
        self.camera_label.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding
        )
        layout.addWidget(self.camera_label, 1)

        progress_row = QtWidgets.QHBoxLayout()
        progress_row.setSpacing(10)
        self.progress_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.progress_slider.setRange(0, 0)
        self.progress_slider.setEnabled(False)
        self.progress_slider.setToolTip("拖动滑块可跳转到指定帧（摄像头不支持跳转）")
        self.progress_label = QtWidgets.QLabel("--")
        self.progress_label.setObjectName("fieldLabel")
        self.progress_label.setMinimumWidth(104)
        self.progress_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        progress_row.addWidget(self.progress_slider, 1)
        progress_row.addWidget(self.progress_label)
        layout.addLayout(progress_row)

        info = QtWidgets.QHBoxLayout()
        info.setSpacing(12)
        self.source_label = QtWidgets.QLabel("正在打开默认考核视频…")
        self.source_label.setObjectName("fieldLabel")
        self.source_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.model_label = QtWidgets.QLabel("模型等待加载…")
        self.model_label.setObjectName("fieldLabel")
        info.addWidget(self.source_label, 1)
        info.addWidget(self.model_label)
        layout.addLayout(info)
        return card

    def _build_side_panel(self) -> QtWidgets.QWidget:
        panel = QtWidgets.QWidget()
        panel.setMinimumWidth(400)
        layout = QtWidgets.QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        result_card, result_layout = self._card("当前识别结果")
        self.class_label = QtWidgets.QLabel("—")
        self.waste_label = QtWidgets.QLabel("—")
        self.confidence_label = QtWidgets.QLabel("—")
        form = QtWidgets.QGridLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(9)
        for row, (caption, widget) in enumerate(
            (
                ("模型类别", self.class_label),
                ("垃圾分类", self.waste_label),
                ("置信度", self.confidence_label),
            )
        ):
            widget.setObjectName("fieldValue")
            widget.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            label = QtWidgets.QLabel(caption)
            label.setObjectName("fieldLabel")
            form.addWidget(label, row, 0)
            form.addWidget(widget, row, 1)
        form.setColumnStretch(1, 1)
        result_layout.addLayout(form)
        layout.addWidget(result_card)

        stats_card, stats_layout = self._card("分拣计数（下位机确认后）")
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(11)
        for row, waste_type in enumerate(
            (WasteType.RECYCLABLE, WasteType.KITCHEN, WasteType.HAZARDOUS, WasteType.OTHER)
        ):
            name = WASTE_NAMES[waste_type]
            color = WASTE_COLORS[waste_type]

            dot = QtWidgets.QLabel()
            dot.setFixedSize(10, 10)
            dot.setStyleSheet("background: {}; border-radius: 5px;".format(color))

            title = QtWidgets.QLabel(name)
            title.setObjectName("fieldValue")

            count = QtWidgets.QLabel("0")
            count.setObjectName("countValue")
            count.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)

            status = QtWidgets.QLabel("正常")
            status.setAlignment(QtCore.Qt.AlignCenter)
            status.setMinimumWidth(56)
            status.setStyleSheet(_pill_qss("#e8f5e9", "#2e7d32"))

            self.count_labels[name] = count
            self.bin_labels[name] = status

            grid.addWidget(dot, row, 0)
            grid.addWidget(title, row, 1)
            grid.addWidget(count, row, 2)
            grid.addWidget(status, row, 3)
        grid.setColumnStretch(1, 1)
        stats_layout.addLayout(grid)

        line = QtWidgets.QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("background: #e9eef6;")
        stats_layout.addWidget(line)

        total_row = QtWidgets.QHBoxLayout()
        total_caption = QtWidgets.QLabel("合计")
        total_caption.setObjectName("fieldLabel")
        self.total_label = QtWidgets.QLabel("0")
        self.total_label.setObjectName("totalValue")
        self.total_label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        total_row.addWidget(total_caption)
        total_row.addStretch(1)
        total_row.addWidget(self.total_label)
        stats_layout.addLayout(total_row)
        layout.addWidget(stats_card)

        log_card, log_layout = self._card("通信日志 TX / RX")
        self.log_browser = QtWidgets.QTextEdit()
        self.log_browser.setObjectName("logView")
        self.log_browser.setReadOnly(True)
        self.log_browser.setMinimumHeight(180)
        self.log_browser.document().setMaximumBlockCount(500)
        log_layout.addWidget(self.log_browser, 1)
        layout.addWidget(log_card, 1)
        return panel

    def _build_controls(self) -> QtWidgets.QWidget:
        bar = QtWidgets.QFrame()
        bar.setObjectName("controlBar")
        layout = QtWidgets.QHBoxLayout(bar)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(10)

        self.video_button = QtWidgets.QPushButton("导入视频")
        self.camera_button = QtWidgets.QPushButton("打开摄像头")
        self.start_button = QtWidgets.QPushButton("开始识别")
        self.start_button.setObjectName("primaryButton")
        self.reset_button = QtWidgets.QPushButton("重置统计")
        self.quit_button = QtWidgets.QPushButton("退出")
        self.quit_button.setObjectName("ghostButton")

        self.video_button.setToolTip("选择本地视频文件作为输入源（mp4 / avi / mov / mkv）")
        self.camera_button.setToolTip("按编号打开摄像头，0 通常是默认摄像头")
        self.start_button.setToolTip("开始或暂停识别；视频结束后会变为「重新播放」")
        self.reset_button.setToolTip("清零四类计数与料箱满载状态")
        self.quit_button.setToolTip("停止工作线程并退出程序")

        layout.addWidget(self.video_button)
        layout.addWidget(self.camera_button)
        layout.addStretch(1)
        layout.addWidget(self.start_button)
        layout.addWidget(self.reset_button)
        layout.addWidget(self.quit_button)
        return bar

    def _connect_signals(self) -> None:
        self.video_button.clicked.connect(self.import_video)
        self.camera_button.clicked.connect(self.open_camera)
        self.start_button.clicked.connect(self.toggle_processing)
        self.reset_button.clicked.connect(self._reset)
        self.quit_button.clicked.connect(self.close)
        self.worker.frame_ready.connect(self.update_frame)
        self.worker.state_changed.connect(self.update_state)
        self.worker.counts_changed.connect(self.update_counts)
        self.worker.bins_changed.connect(self.update_bins)
        self.worker.detection_changed.connect(self.update_detection)
        self.worker.model_changed.connect(self.model_label.setText)
        self.worker.source_changed.connect(self.source_label.setText)
        self.worker.source_finished.connect(self.on_source_finished)
        self.worker.log_message.connect(self.append_log)
        self.worker.connection_changed.connect(self.update_connection)
        self.worker.fps_changed.connect(
            lambda value: self.fps_label.setText("{:.0f}".format(value))
        )
        self.worker.progress_changed.connect(self.update_progress)
        self.progress_slider.sliderReleased.connect(self.seek_to_slider)

    # ------------------------------------------------------------ 交互与响应

    @QtCore.pyqtSlot()
    def import_video(self) -> None:
        """选择本地视频并交给工作线程切换输入源。"""
        default_dir = Path(__file__).resolve().parent.parent / "assets"
        path, _selected = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "选择视频文件",
            str(default_dir),
            "视频文件 (*.mp4 *.avi *.mov *.mkv);;所有文件 (*)",
        )
        if not path:
            self.append_log("已取消导入视频")
            return
        self.worker.request_source("video", path)
        self.append_log("已请求切换视频：{}，点击「开始识别」运行".format(Path(path).name))

    @QtCore.pyqtSlot()
    def open_camera(self) -> None:
        """选择摄像头编号并切换输入源。"""
        index, accepted = QtWidgets.QInputDialog.getInt(
            self, "打开摄像头", "摄像头编号：", 0, 0, 9, 1
        )
        if not accepted:
            self.append_log("已取消打开摄像头")
            return
        self.worker.request_source("camera", str(index))
        self.append_log("已请求切换摄像头 {}，点击「开始识别」运行".format(index))

    @QtCore.pyqtSlot()
    def _reset(self) -> None:
        self.worker.request_reset()
        self.append_log("已请求重置统计")

    def _set_processing(self, enabled: bool) -> None:
        self._processing = enabled
        if enabled:
            self.worker.start_processing()
            self.start_button.setText("暂停识别")
        else:
            self.worker.pause_processing()
            self.start_button.setText("开始识别")

    @QtCore.pyqtSlot()
    def toggle_processing(self) -> None:
        self._set_processing(not self._processing)
        self.append_log("视觉识别已{}".format("启动" if self._processing else "暂停"))

    @QtCore.pyqtSlot()
    def on_source_finished(self) -> None:
        self._processing = False
        self.start_button.setText("重新播放")

    @QtCore.pyqtSlot(QtGui.QImage)
    def update_frame(self, image: QtGui.QImage) -> None:
        pixmap = QtGui.QPixmap.fromImage(image)
        self.camera_label.setPixmap(
            pixmap.scaled(
                self.camera_label.size(),
                QtCore.Qt.KeepAspectRatio,
                QtCore.Qt.SmoothTransformation,
            )
        )

    @QtCore.pyqtSlot(int, int)
    def update_progress(self, current: int, total: int) -> None:
        """同步播放进度；用户正在拖动时不回写，避免和鼠标抢滑块。"""
        if total <= 0:
            self.progress_slider.setEnabled(False)
            self.progress_slider.setRange(0, 0)
            self.progress_label.setText("--")
            return

        if self.progress_slider.maximum() != total - 1:
            self.progress_slider.setRange(0, total - 1)
        self.progress_slider.setEnabled(True)
        if not self.progress_slider.isSliderDown():
            self.progress_slider.setValue(min(max(current, 0), total - 1))
        self.progress_label.setText("{} / {} 帧".format(min(current, total), total))

    @QtCore.pyqtSlot()
    def seek_to_slider(self) -> None:
        """松开滑块才发跳转请求，避免拖动过程中反复 seek。"""
        self.worker.request_seek(self.progress_slider.value())

    @QtCore.pyqtSlot(object)
    def update_detection(self, detection: Detection) -> None:
        if detection is None:
            self.class_label.setText("—")
            self.waste_label.setText("—")
            self.waste_label.setStyleSheet("")
            self.confidence_label.setText("—")
            return
        self.class_label.setText(detection.class_name)
        self.waste_label.setText(WASTE_NAMES[detection.waste_type])
        self.waste_label.setStyleSheet(
            "color: {};".format(WASTE_COLORS[detection.waste_type])
        )
        self.confidence_label.setText("{:.1f}%".format(detection.confidence * 100))

    @QtCore.pyqtSlot(object)
    def update_counts(self, values: dict) -> None:
        total = 0
        for name, value in values.items():
            if name in self.count_labels:
                self.count_labels[name].setText(str(value))
            total += int(value)
        self.total_label.setText(str(total))

    @QtCore.pyqtSlot(object)
    def update_bins(self, values: dict) -> None:
        for name, is_full in values.items():
            if name in self.bin_labels:
                label = self.bin_labels[name]
                label.setText("满载" if is_full else "正常")
                if is_full:
                    label.setStyleSheet(_pill_qss("#fdecec", "#b91c1c"))
                else:
                    label.setStyleSheet(_pill_qss("#e8f5e9", "#2e7d32"))

    @QtCore.pyqtSlot(str)
    def update_state(self, text: str) -> None:
        self.state_label.setText(text)
        background, foreground = STATE_TONES.get(text, ("#eef2f7", "#42526e"))
        self.state_label.setStyleSheet(_pill_qss(background, foreground))

    @QtCore.pyqtSlot(str)
    def append_log(self, message: str) -> None:
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        if message.startswith("TX"):
            tone = "#60a5fa"
        elif message.startswith("RX"):
            tone = "#4ade80"
        elif any(word in message for word in ("错误", "失败", "异常", "未连接")):
            tone = "#f87171"
        else:
            tone = "#cbd5e1"
        self.log_browser.append(
            '<span style="color:#64748b">[{}]</span> '
            '<span style="color:{}">{}</span>'.format(
                timestamp, tone, html.escape(message)
            )
        )
        self.log_browser.verticalScrollBar().setValue(
            self.log_browser.verticalScrollBar().maximum()
        )

    @QtCore.pyqtSlot(bool)
    def update_connection(self, connected: bool) -> None:
        self.connection_label.setText("已连接" if connected else "未连接")
        if connected:
            self.connection_label.setStyleSheet(_pill_qss("#e8f5e9", "#1b7f3b"))
        else:
            self.connection_label.setStyleSheet(_pill_qss("#fdecec", "#b91c1c"))

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self.worker.stop()
        if not self.worker.wait(5000):
            self.append_log("工作线程未在规定时间内退出")
        event.accept()
