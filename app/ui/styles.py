"""Shared dark UI stylesheet."""

APP_STYLE = """
* {
    font-family: "Segoe UI", "SF Pro Text", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog, QWidget#Root {
    background-color: #12141a;
    color: #e8eaed;
}
QLabel {
    color: #e8eaed;
}
QLabel#Title {
    font-size: 16px;
    font-weight: 600;
    color: #ffffff;
}
QLabel#Timer {
    font-size: 22px;
    font-weight: 700;
    font-family: "Cascadia Mono", "Consolas", monospace;
    color: #ffffff;
}
QLabel#Status {
    color: #9aa0a6;
    font-size: 12px;
}
QLabel#RecDot {
    color: #ff3b30;
    font-size: 18px;
    font-weight: 700;
}
QPushButton {
    background-color: #2a2f3a;
    color: #e8eaed;
    border: 1px solid #3c4250;
    border-radius: 8px;
    padding: 8px 14px;
    min-height: 18px;
}
QPushButton:hover {
    background-color: #343b49;
    border-color: #5a6478;
}
QPushButton:pressed {
    background-color: #1e222b;
}
QPushButton:disabled {
    color: #6b7280;
    background-color: #1a1d24;
}
QPushButton#RecordBtn {
    background-color: #c62828;
    border-color: #e53935;
    font-weight: 600;
    min-width: 96px;
}
QPushButton#RecordBtn:hover {
    background-color: #d32f2f;
}
QPushButton#RecordBtn[recording="true"] {
    background-color: #37474f;
    border-color: #546e7a;
}
QPushButton#StopBtn {
    background-color: #455a64;
    border-color: #607d8b;
    font-weight: 600;
}
QPushButton#Primary {
    background-color: #1565c0;
    border-color: #1e88e5;
    font-weight: 600;
}
QPushButton#Primary:hover {
    background-color: #1976d2;
}
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {
    background-color: #1c2028;
    color: #e8eaed;
    border: 1px solid #3c4250;
    border-radius: 6px;
    padding: 6px 8px;
    min-height: 20px;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background-color: #1c2028;
    color: #e8eaed;
    selection-background-color: #1565c0;
    border: 1px solid #3c4250;
}
QCheckBox {
    color: #e8eaed;
    spacing: 8px;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #5a6478;
    background: #1c2028;
}
QCheckBox::indicator:checked {
    background: #1e88e5;
    border-color: #1e88e5;
}
QGroupBox {
    border: 1px solid #2f3542;
    border-radius: 10px;
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #b0b6c0;
}
QTabWidget::pane {
    border: 1px solid #2f3542;
    border-radius: 8px;
    top: -1px;
    background: #151820;
}
QTabBar::tab {
    background: #1c2028;
    color: #9aa0a6;
    padding: 8px 16px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background: #151820;
    color: #ffffff;
    border: 1px solid #2f3542;
    border-bottom: none;
}
QSlider::groove:horizontal {
    height: 6px;
    background: #2a2f3a;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    width: 14px;
    margin: -5px 0;
    background: #1e88e5;
    border-radius: 7px;
}
QToolTip {
    background-color: #1c2028;
    color: #e8eaed;
    border: 1px solid #3c4250;
    padding: 4px;
}
QScrollArea {
    border: none;
    background: transparent;
}
"""

OVERLAY_STYLE = """
QWidget#OverlayRoot {
    background-color: rgba(18, 20, 26, 230);
    border: 1px solid rgba(90, 100, 120, 180);
    border-radius: 14px;
}
QLabel {
    color: #e8eaed;
    background: transparent;
}
QLabel#Timer {
    font-size: 18px;
    font-weight: 700;
    font-family: "Cascadia Mono", "Consolas", monospace;
    color: #ffffff;
}
QLabel#Meta {
    color: #9aa0a6;
    font-size: 11px;
}
QLabel#ShotToast {
    color: #ffffff;
    background-color: rgba(46, 125, 50, 230);
    border-radius: 8px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton {
    background-color: rgba(42, 47, 58, 230);
    color: #e8eaed;
    border: 1px solid #3c4250;
    border-radius: 8px;
    padding: 6px 10px;
    min-height: 28px;
    max-height: 32px;
}
QPushButton:hover {
    background-color: rgba(52, 59, 73, 240);
}
QPushButton:disabled {
    color: #6b7280;
    background-color: rgba(30, 34, 42, 200);
}
QPushButton#RecordBtn {
    background-color: #c62828;
    border-color: #e53935;
    font-weight: 600;
    padding: 4px 8px;
}
QPushButton#RecordBtn[recording="true"] {
    background-color: #455a64;
    border-color: #607d8b;
}
QPushButton#ActionBtn {
    font-weight: 600;
    padding: 4px 8px;
}
QPushButton#ShotBtn {
    font-size: 15px;
    padding: 4px;
}
QPushButton#ShotBtn[flash="true"] {
    background-color: #2e7d32;
    border-color: #66bb6a;
    color: #ffffff;
}
QPushButton#ShotBtn:disabled {
    /* never look disabled — rapid multi-shot must stay tappable */
    color: #e8eaed;
    background-color: rgba(42, 47, 58, 230);
}
QPushButton#IconBtn {
    padding: 4px;
    font-size: 14px;
}
"""
