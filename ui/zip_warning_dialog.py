from __future__ import annotations

import os
import shutil
import tempfile

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QStyle,
    QVBoxLayout,
)

from core import file_ops

# ダイアログの結果 (呼び出し側が判別に使う)
RESULT_EXTRACT = "extract"    # 展開を続ける / 開く
RESULT_CANCEL = "cancel"      # 中止する
RESULT_PREVIEW = "preview"    # 中身だけ見る

_SETTINGS_KEY = "zip_warning/suppressed"
_MAX_REMEMBERED = 100  # 記憶するファイル数の上限 (古いものから捨てる)


def _settings() -> QSettings:
    return QSettings("KotaOkano", "NextGenFiler")


def _identity(archive: str, suffix: str = "") -> str:
    """「次回から確認しない」の識別子 (パス + サイズ + 更新日時)。"""
    try:
        stat = os.stat(archive)
    except OSError:
        return ""
    path = os.path.normcase(os.path.abspath(archive))
    return f"{path}|{stat.st_size}|{stat.st_mtime_ns}|{suffix}"


def _remembered() -> list:
    value = _settings().value(_SETTINGS_KEY, [])
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    # 設定が壊れている (数値など) ときは記憶なしとして扱う
    return []


def is_zip_warning_suppressed(archive: str, suffix: str = "") -> bool:
    """このファイルで「次回から確認しない」が記録済みかどうか。"""
    identity = _identity(archive, suffix)
    return bool(identity) and identity in _remembered()


def remember_zip_warning(archive: str, suffix: str = ""):
    """このファイルでは次回から警告を出さないよう記録する。"""
    identity = _identity(archive, suffix)
    if not identity:
        return
    remembered = [item for item in _remembered() if item != identity]
    remembered.append(identity)
    settings = _settings()
    settings.setValue(_SETTINGS_KEY, remembered[-_MAX_REMEMBERED:])
    settings.sync()


def _plain_label(text: str, word_wrap: bool = False) -> QLabel:
    """外部由来の文字列 (ファイル名など) を表示するラベル。

    QLabel の既定 (AutoText) では <b> のようなファイル名が HTML と
    して解釈され、表示が崩れたりリンク化したりするため、
    プレーンテキストとして固定する。
    """
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(word_wrap)
    return label


class ZipWarningDialog(QDialog):
    """非常に大きな ZIP を展開しようとしたときの確認ダイアログ。

    結果は result_action (RESULT_EXTRACT / RESULT_CANCEL / RESULT_PREVIEW)
    で判別する。Esc やウィンドウを閉じた場合は中止として扱う。
    """

    def __init__(
        self,
        assessment: file_ops.ZipAssessment,
        dest_dir: str = "",
        parent=None,
        show_preview: bool = True,
        proceed_label: str = "展開を続ける",
    ):
        super().__init__(parent)
        self.assessment = assessment
        self.result_action = RESULT_CANCEL
        self.setWindowTitle("展開の確認")
        self.setMinimumWidth(520)

        dest_dir = dest_dir or tempfile.gettempdir()
        try:
            usage = shutil.disk_usage(dest_dir)
        except OSError:
            usage = None

        layout = QVBoxLayout(self)

        # 見出し (標準の警告アイコン + タイトル)
        heading = QHBoxLayout()
        icon_label = QLabel()
        icon = self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
        icon_label.setPixmap(icon.pixmap(40, 40))
        heading.addWidget(icon_label)
        title = _plain_label(
            "非常に大きなファイルが展開されようとしています", word_wrap=True
        )
        title_font = title.font()
        title_font.setBold(True)
        title_font.setPointSize(title_font.pointSize() + 2)
        title.setFont(title_font)
        heading.addWidget(title, 1)
        layout.addLayout(heading)

        description = _plain_label(self._description_text(), word_wrap=True)
        layout.addWidget(description)

        layout.addWidget(self._info_card())
        layout.addLayout(self._drive_bars(dest_dir, usage))

        self.trust_check = QCheckBox(
            "送信元を信頼しており、リスクを理解した上で展開します"
        )
        self.trust_check.toggled.connect(self._update_proceed_enabled)
        layout.addWidget(self.trust_check)

        self.remember_check = QCheckBox("このファイルでは次回から確認しない")
        layout.addWidget(self.remember_check)

        buttons = QHBoxLayout()
        cancel_button = QPushButton("中止する（推奨）")
        cancel_button.setDefault(True)
        cancel_button.clicked.connect(self.reject)
        buttons.addWidget(cancel_button)
        buttons.addStretch()
        if show_preview:
            preview_button = QPushButton("中身だけ見る")
            preview_button.setAutoDefault(False)
            preview_button.clicked.connect(lambda: self._finish(RESULT_PREVIEW))
            buttons.addWidget(preview_button)
        self.proceed_button = QPushButton(proceed_label)
        self.proceed_button.setAutoDefault(False)
        self.proceed_button.clicked.connect(lambda: self._finish(RESULT_EXTRACT))
        buttons.addWidget(self.proceed_button)
        layout.addLayout(buttons)

        self._update_proceed_enabled()

    @property
    def remember_requested(self) -> bool:
        return self.remember_check.isChecked()

    def _description_text(self) -> str:
        reasons = self.assessment.reasons
        if self.assessment.exceeds_free_space:
            return (
                "展開後のサイズが、展開先の空き容量を超えています。"
                "このままでは展開できないため、空き容量を増やすか、"
                "別の場所に展開してください。"
            )
        if file_ops.ZIP_WARN_RATIO in reasons:
            return (
                "元のサイズに比べて展開後のサイズが異常に大きいため、"
                "パソコンが重くなったり、ストレージが圧迫されたりする"
                "可能性があります。信頼できる相手から受け取ったファイルですか？"
            )
        if file_ops.ZIP_WARN_ENTRIES in reasons:
            return (
                "含まれるファイルの数が非常に多いため、展開に長い時間が"
                "かかったり、パソコンが重くなったりする可能性があります。"
                "信頼できる相手から受け取ったファイルですか？"
            )
        return (
            "展開後のサイズが非常に大きいため、ストレージが圧迫されたり、"
            "展開に長い時間がかかったりする可能性があります。"
            "信頼できる相手から受け取ったファイルですか？"
        )

    def _info_card(self) -> QFrame:
        assessment = self.assessment
        card = QFrame()
        card.setObjectName("zipWarningCard")
        # 背景色はパレット連動にして、将来のダークモードでも崩れないようにする
        card.setStyleSheet(
            "QFrame#zipWarningCard {"
            " background-color: palette(alternate-base);"
            " border: 1px solid palette(mid);"
            " border-radius: 8px;"
            "}"
            "QFrame#zipWarningCard QLabel { background: transparent; }"
        )
        form = QFormLayout(card)
        form.addRow("ファイル名", _plain_label(assessment.display_name, word_wrap=True))
        form.addRow(
            "サイズ変化",
            _plain_label(
                f"{file_ops.format_size(assessment.archive_size)} → "
                f"{file_ops.format_size(assessment.total_size)}"
                f"（約 {assessment.ratio:,.0f} 倍）"
            ),
        )
        form.addRow("項目数", _plain_label(f"{assessment.entry_count:,} 件"))
        if assessment.largest_name:
            largest = _plain_label(
                f"{assessment.largest_name}"
                f"（{file_ops.format_size(assessment.largest_size)}）",
                word_wrap=True,
            )
            form.addRow("一番大きいファイル", largest)
        return card

    def _drive_bars(self, dest_dir: str, usage) -> QVBoxLayout:
        layout = QVBoxLayout()
        drive = os.path.splitdrive(os.path.abspath(dest_dir))[0]
        drive_label = f"{drive} ドライブ" if drive else "展開先"
        if usage is None or usage.total <= 0:
            layout.addWidget(_plain_label(f"{drive_label}の空き容量を確認できませんでした"))
            return layout

        total_size = self.assessment.total_size
        free_after = usage.free - total_size
        if free_after >= 0:
            summary = (
                f"{drive_label}の空き容量: {file_ops.format_size(usage.free)}"
                f" → 残り {file_ops.format_size(free_after)}"
            )
        else:
            summary = (
                f"{drive_label}の空き容量: {file_ops.format_size(usage.free)}"
                f"（{file_ops.format_size(-free_after)} 不足しています）"
            )
        layout.addWidget(_plain_label(summary))

        # 展開前後の使用量を2段のバーで見せる
        for caption, used in (
            ("現在", usage.used),
            ("展開後", min(usage.used + total_size, usage.total)),
        ):
            row = QHBoxLayout()
            row.addWidget(_plain_label(caption))
            bar = QProgressBar()
            bar.setRange(0, 1000)
            bar.setValue(round(used / usage.total * 1000))
            bar.setFormat(f"{used / usage.total * 100:.1f}% 使用")
            if caption == "展開後":
                remaining_ratio = free_after / usage.total
                if free_after < 0 or remaining_ratio < 0.05:
                    color = "#d32f2f"  # 赤
                elif remaining_ratio < 0.10:
                    color = "#ef6c00"  # オレンジ
                else:
                    color = ""
                if color:
                    bar.setStyleSheet(
                        f"QProgressBar::chunk {{ background-color: {color}; }}"
                    )
            row.addWidget(bar, 1)
            layout.addLayout(row)
        return layout

    def _update_proceed_enabled(self):
        # 信頼チェックが入るまで続行できない。空き容量不足のときは常時無効
        self.proceed_button.setEnabled(
            self.trust_check.isChecked() and not self.assessment.exceeds_free_space
        )

    def _finish(self, action: str):
        self.result_action = action
        self.accept()
