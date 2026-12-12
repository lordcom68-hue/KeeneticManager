from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.web_style import set_adaptive_style
from ui.widgets.refresh_button import AddToolButton, RefreshToolButton
from ui.widgets.router_action_panel import (
    RouterMonitorActionPanel,
)
from ui.widgets.router_availability_panel import RouterAvailabilityPanel
from ui.widgets.router_list import (
    RouterListWidget,
)


class RouterRosterSidebar(QWidget):
    """Saved-profile controls and rows, independent of the selected router's pages."""

    def __init__(
        self,
        *,
        monitor_intervals: dict[str, int],
        interval_ms: int,
        auto_refresh_enabled: bool,
        reachability_checks_enabled: bool,
    ) -> None:
        super().__init__()
        # A QWidget subclass only paints its QSS background with this opt-in.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        left_panel = self
        left_panel.setObjectName("fleetSidebar")
        left_layout = QVBoxLayout(left_panel)
        self.left_panel_layout = left_layout

        left_header = QWidget(left_panel)
        left_header_layout = QHBoxLayout(left_header)
        left_header_layout.setContentsMargins(0, 0, 0, 0)
        left_header_layout.setSpacing(6)

        left_title = QLabel("Роутеры", left_header)
        set_adaptive_style(left_title, "font-size: 20px; font-weight: bold;")

        self.refresh_button = RefreshToolButton(
            left_header,
            glyph_size=20,
        )
        self.refresh_button.setObjectName("routerHeaderAction")
        self.refresh_button.setFixedSize(34, 34)
        self.refresh_button.setToolTip("Обновить все подключённые роутеры")
        self.refresh_button.setAccessibleName("Обновить все подключённые роутеры")

        self.add_button = AddToolButton(
            left_header,
            glyph_size=18,
        )
        self.add_button.setObjectName("routerHeaderAction")
        self.add_button.setFixedSize(34, 34)
        self.add_button.setToolTip("Добавить роутер")
        self.add_button.setAccessibleName("Добавить роутер")

        left_header_layout.addWidget(left_title)
        left_header_layout.addStretch()
        left_header_layout.addWidget(self.refresh_button)
        left_header_layout.addWidget(self.add_button)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Поиск по названию, IP или KeenDNS...")

        self.monitor_controls = QWidget()
        monitor_layout = QGridLayout(self.monitor_controls)
        monitor_layout.setContentsMargins(0, 0, 0, 0)
        monitor_layout.setHorizontalSpacing(8)
        monitor_layout.setVerticalSpacing(4)

        self.auto_refresh_checkbox = QCheckBox("Автообновление данных")
        self.auto_refresh_checkbox.setChecked(auto_refresh_enabled)
        self.auto_refresh_checkbox.setToolTip(
            "Обновляет данные только у "
            "подключённых роутеров. Проверка доступности "
            "настраивается отдельно."
        )

        self.refresh_interval_combo = QComboBox()
        self.refresh_interval_combo.addItems(monitor_intervals.keys())
        interval_name = next(
            (name for name, value in monitor_intervals.items() if value == interval_ms),
            "2 секунды",
        )
        self.refresh_interval_combo.setCurrentText(interval_name)
        self.refresh_interval_combo.setToolTip(
            "Минимальная пауза после завершения предыдущего "
            "обновления. Запросы одного роутера не перекрываются."
        )

        self.reachability_checkbox = QCheckBox("Проверять доступность")
        self.reachability_checkbox.setChecked(reachability_checks_enabled)
        self.reachability_checkbox.setToolTip(
            "Отдельно проверяет доступность всех сохранённых "
            "роутеров и обновляет цветные индикаторы списка."
        )

        monitor_layout.addWidget(
            self.auto_refresh_checkbox,
            0,
            0,
        )
        monitor_layout.addWidget(
            self.refresh_interval_combo,
            0,
            1,
        )
        monitor_layout.addWidget(
            self.reachability_checkbox,
            1,
            0,
            1,
            2,
        )

        self.router_list = RouterListWidget()
        self.router_list.setObjectName("fleetList")
        self.router_list.setAccessibleName("Сохранённые роутеры")
        self.router_list.setMinimumWidth(235)

        self.router_action_panel = RouterMonitorActionPanel(left_panel)
        self.connect_button = self.router_action_panel.connect_button
        self.disconnect_button = self.router_action_panel.disconnect_button

        management_actions = QWidget(left_panel)
        management_layout = QHBoxLayout(management_actions)
        management_layout.setContentsMargins(0, 0, 0, 0)
        management_layout.setSpacing(8)

        self.edit_button = QPushButton(
            "Изменить",
            management_actions,
        )
        self.edit_button.setObjectName("routerEditButton")
        self.delete_button = QPushButton(
            "Удалить",
            management_actions,
        )
        self.delete_button.setObjectName("routerDeleteButton")

        management_layout.addWidget(self.edit_button, 1)
        management_layout.addWidget(self.delete_button, 1)

        self.refresh_button.setEnabled(False)
        self.edit_button.setEnabled(False)
        self.delete_button.setEnabled(False)

        left_layout.addWidget(left_header)
        left_layout.addWidget(self.search_input)
        self.poll_options = QPushButton("Параметры мониторинга")
        self.poll_options.setCheckable(True)
        self.poll_options.setToolTip("Частота обновления и фоновая проверка доступности")
        self.poll_options.toggled.connect(self.monitor_controls.setVisible)
        self.monitor_controls.hide()
        left_layout.addWidget(self.poll_options)
        left_layout.addWidget(self.monitor_controls)
        left_layout.addWidget(self.router_list, 1)
        self.availability_panel = RouterAvailabilityPanel(self)
        left_layout.addWidget(self.availability_panel)
        left_layout.addWidget(self.router_action_panel)
        left_layout.addWidget(management_actions)
