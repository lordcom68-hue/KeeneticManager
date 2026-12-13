import os
from pathlib import Path

from PySide6.QtCore import QSettings, QSignalBlocker, Qt, QTimer, Slot
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedLayout,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.app_profile import (
    SETTINGS_APPLICATION,
    SETTINGS_ORGANIZATION,
)
from core.app_version import APP_NAME, APP_VERSION
from core.database import Database
from core.network_values import wifi_interfaces
from ui.controllers.internet_actions_controller import (
    InternetActionsController,
)
from ui.controllers.monitoring_dashboard_presenter import (
    MonitoringDashboardPresenter,
    TrafficHistory,
    _format_connection_method,
    compatibility_feature_state,
    normalized_traffic_speed,
    percentage_value,
    show_router_information,
)
from ui.controllers.router_availability_controller import RouterAvailabilityController
from ui.controllers.router_connection_controller import (
    RouterConnectionController,
)
from ui.controllers.router_diagnostics_controller import RouterDiagnosticsController
from ui.controllers.router_interface_actions_controller import RouterInterfaceActionsController
from ui.controllers.router_rescue_mode_controller import (
    RouterRescueModeController,
    rescue_mode_action_completed,
)
from ui.controllers.router_roster_controller import RouterRosterController
from ui.controllers.router_self_check_controller import (
    RouterSelfCheckController,
)
from ui.controllers.router_wifi_actions_controller import RouterWifiActionsController
from ui.controllers.settings_tab_controller import SettingsTabController
from ui.dialogs.firmware_inspection_dialog import (
    FirmwareComparisonWorker,
    FirmwareInspectionWorker,
    FirmwareRouterCheckWorker,
)
from ui.dialogs.smb_file_manager import SmbFileManagerDialog
from ui.dialogs.wired_ipoe_dialog import (
    CableInternetCreationDialog,
)
from ui.dialogs.wireless_isp_dialog import (
    WirelessIspCreationDialog,
)
from ui.theme import apply_application_theme
from ui.web_style import web_mode
from ui.widgets.clients_tab import ClientsTab
from ui.widgets.connection_card import ConnectionCard
from ui.widgets.internet_tab import InternetTab
from ui.widgets.journal_tab import JournalTab
from ui.widgets.monitoring_dashboard import MonitoringDashboard, create_dashboard_card
from ui.widgets.port_card import PortCard
from ui.widgets.router_header import RouterHeader
from ui.widgets.router_list import (
    ROUTER_STATUS_ROLE as ROUTER_LIST_STATUS_ROLE,
)
from ui.widgets.router_roster_sidebar import RouterRosterSidebar
from ui.widgets.wifi_settings_tab import WiFiSettingsTab
from ui.widgets.workspace import FleetOverview, Workspace

MONITOR_INTERVALS = {
    "1 секунда": 1_000,
    "2 секунды": 2_000,
    "5 секунд": 5_000,
    "10 секунд": 10_000,
    "30 секунд": 30_000,
    "60 секунд": 60_000,
}


def coerce_bool_setting(
    value: object,
    default: bool,
) -> bool:
    if isinstance(value, bool):
        return value

    if isinstance(value, (int, float)):
        return bool(value)

    normalized = str(value or "").strip().lower()

    if normalized in {"1", "true", "yes", "on", "да"}:
        return True

    if normalized in {"0", "false", "no", "off", "нет"}:
        return False

    return bool(default)


def load_monitor_preferences(
    settings: QSettings,
) -> tuple[int, bool, bool]:
    allowed_intervals = set(MONITOR_INTERVALS.values())

    try:
        interval_ms = int(
            settings.value(
                "monitor/interval_ms",
                2_000,
            )
        )
    except (TypeError, ValueError):
        interval_ms = 2_000

    if interval_ms not in allowed_intervals:
        interval_ms = 2_000

    auto_refresh_enabled = coerce_bool_setting(
        settings.value(
            "monitor/auto_refresh_enabled",
            True,
        ),
        True,
    )
    reachability_enabled = coerce_bool_setting(
        settings.value(
            "monitor/reachability_enabled",
            True,
        ),
        True,
    )
    return (
        interval_ms,
        auto_refresh_enabled,
        reachability_enabled,
    )


def create_application_settings() -> QSettings:
    portable_path = os.environ.get(
        "KEENETIC_MANAGER_SETTINGS_FILE",
        "",
    ).strip()
    if portable_path:
        settings_path = Path(portable_path).expanduser().resolve()
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        return QSettings(
            str(settings_path),
            QSettings.Format.IniFormat,
        )
    return QSettings(
        SETTINGS_ORGANIZATION,
        SETTINGS_APPLICATION,
    )


class MainWindow(QMainWindow):
    ROUTER_ID_ROLE = Qt.ItemDataRole.UserRole
    ROUTER_STATUS_ROLE = ROUTER_LIST_STATUS_ROLE
    TAB_TITLES = (
        "Мониторинг",
        "Интернет",
        "Wi-Fi",
        "Клиенты",
        "Настройки",
        "Журнал",
    )

    # Application shell, stable tab pages and navigation

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("routerWorkspaceWindow")

        self.database = Database()
        self.settings = create_application_settings()
        (
            self.monitor_interval_ms,
            self.auto_refresh_enabled,
            self.reachability_checks_enabled,
        ) = load_monitor_preferences(self.settings)
        self.monitor_intervals = dict(MONITOR_INTERVALS)
        self.routers: list[dict] = []
        self.router_profiles_by_id: dict[int, dict] = {}
        self.router_items_by_id: dict[int, QListWidgetItem] = {}

        self._shutdown_in_progress = False
        self._shutdown_ready = False
        self._shutdown_threads: list[object] = []
        self._shutdown_poll_timer = QTimer(self)
        self._shutdown_poll_timer.setInterval(100)
        self._shutdown_poll_timer.timeout.connect(self._poll_shutdown_threads)

        # Состояние, уже сохранённое в SQLite. Оно позволяет
        # не выполнять UPDATE и повторный SELECT каждые две
        # секунды на каждом успешном цикле мониторинга.
        self.persisted_router_status: dict[int, bool] = {}
        self.last_seen_persisted_at: dict[int, float] = {}
        self.last_seen_write_interval_seconds = 60.0

        self.connection_results: dict[int, object] = {}
        # Последний результат сохраняется и после подтверждённого
        # отключения, чтобы офлайн-архив содержал причину сбоя.
        self.last_monitor_results: dict[int, object] = {}
        self.pending_rescue_modes: dict[int, str] = {}
        self.pending_rescue_handoffs: set[int] = set()

        # Открытый мастер кабельного Интернета получает свежий
        # список LAN-портов из каждого нового снимка роутера.
        self.active_cable_dialogs: dict[
            int,
            CableInternetCreationDialog,
        ] = {}

        # Открытый мастер Wireless ISP получает свежую
        # доступность диапазонов и результаты сканирования.
        self.active_wireless_isp_dialogs: dict[
            int,
            WirelessIspCreationDialog,
        ] = {}

        # Режим разработчика хранится отдельно для каждого
        # роутера и доступен даже без активного подключения.
        self.developer_mode_by_router: dict[int, bool] = {}
        self.router_self_check_controller = RouterSelfCheckController(self)
        self.firmware_inspection_worker: (
            FirmwareInspectionWorker | FirmwareComparisonWorker | FirmwareRouterCheckWorker | None
        ) = None

        # Открытые SMB-окна храним по ID роутера, чтобы окно
        # не уничтожалось сборщиком мусора.
        self.smb_file_managers: dict[
            int,
            SmbFileManagerDialog,
        ] = {}

        # Независимая доступность всех добавленных роутеров.
        # Она не означает полноценное подключение к мониторингу.
        self.router_reachability: dict[
            int,
            bool | None,
        ] = {}
        self.router_reachable_address: dict[
            int,
            str,
        ] = {}
        self.stale_router_reachability: set[int] = set()

        self.router_connection_controller = RouterConnectionController(self)
        self.settings_tab_controller = SettingsTabController(self)
        self.roster_controller = RouterRosterController(self)
        self.dashboard_presenter = MonitoringDashboardPresenter(self)
        self.diagnostics_controller = RouterDiagnosticsController(self)
        self.wifi_actions_controller = RouterWifiActionsController(self)
        self.interface_actions_controller = RouterInterfaceActionsController(self)
        self.rescue_mode_controller = RouterRescueModeController(self)
        # Совместимые aliases для вкладок и существующих обработчиков.
        self.router_monitors = self.router_connection_controller.monitors
        self.stopping_router_monitors = self.router_connection_controller.stopping_monitors
        self.router_status_worker = self.router_connection_controller.status_worker
        self.availability_controller = RouterAvailabilityController(
            self,
            self.database.availability_history,
            enabled=self.reachability_checks_enabled,
            freshness_seconds=self.router_status_worker.freshness_seconds,
        )
        freshness_changed = getattr(self.router_status_worker, "freshness_changed", None)
        if freshness_changed is not None:
            freshness_changed.connect(self.router_freshness_changed)

        # Результаты групповых операций над объединённой
        # Wi-Fi сетью 2.4/5 ГГц. Окно показывается один раз
        # после завершения команд для всех интерфейсов.
        self.pending_interface_batches: dict[
            int,
            dict[str, object],
        ] = {}

        self.traffic_history: dict[
            tuple[int, str],
            TrafficHistory,
        ] = {}
        # Каждый подключённый роутер обновляется
        # собственным RouterMonitor.

        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.resize(1400, 850)
        self.setMinimumSize(900, 600)

        self.create_interface()
        self.connect_signals()
        self.load_routers()

        self.router_connection_controller.start_status_worker(self.routers)

        # До первого успешного подключения все динамические
        # поля и разделы остаются пустыми.
        current_router_id = self.get_selected_router_id()

        if current_router_id is None or current_router_id not in self.connection_results:
            self.clear_router_state()

    def create_interface(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal)

        self._create_router_sidebar()
        header_card = self._create_router_header()
        dashboard_scroll = self._create_monitoring_dashboard()

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setSpacing(14)
        self._create_workspace_tabs(dashboard_scroll)
        right_layout.addWidget(header_card)
        right_layout.addWidget(self.tabs)

        splitter.addWidget(self.router_sidebar)
        splitter.addWidget(right_panel)
        splitter.setSizes([330, 1170])
        splitter.setStretchFactor(1, 1)
        splitter.setChildrenCollapsible(False)

        self.workspace = Workspace(splitter, "web" if web_mode() else "night")
        self.workspace.section_requested.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self.workspace.set_section)
        self.workspace.appearance_requested.connect(self.toggle_workspace_theme)
        self.tabs.tabBar().hide()
        self.journal_tab_button.hide()
        self.setCentralWidget(self.workspace)
        self.set_router_content_connected(False)
        self.statusBar().showMessage("Готово")

    def _create_router_sidebar(self) -> None:
        sidebar = self.router_sidebar = RouterRosterSidebar(
            monitor_intervals=self.monitor_intervals,
            interval_ms=self.monitor_interval_ms,
            auto_refresh_enabled=self.auto_refresh_enabled,
            reachability_checks_enabled=self.reachability_checks_enabled,
        )
        self.router_list = sidebar.router_list
        self.left_panel_layout = sidebar.left_panel_layout
        self.refresh_button = sidebar.refresh_button
        self.add_button = sidebar.add_button
        self.edit_button = sidebar.edit_button
        self.delete_button = sidebar.delete_button
        self.connect_button = sidebar.connect_button
        self.disconnect_button = sidebar.disconnect_button
        self.search_input = sidebar.search_input
        self.monitor_controls = sidebar.monitor_controls
        self.auto_refresh_checkbox = sidebar.auto_refresh_checkbox
        self.reachability_checkbox = sidebar.reachability_checkbox
        self.refresh_interval_combo = sidebar.refresh_interval_combo
        self.router_action_panel = sidebar.router_action_panel
        self.poll_options = sidebar.poll_options
        self.availability_controller.attach(sidebar.availability_panel)

    def _create_router_header(self) -> RouterHeader:
        header = RouterHeader()
        self.router_title = header.router_title
        self.status_label = header.status_label
        self.router_address_links = header.router_address_links
        self.connected_address_label = header.connected_address_label
        self.port_overview = header.port_overview
        self.rescue_mode_switch = header.rescue_mode_switch
        header.rescue_mode_switch.mode_requested.connect(self.change_rescue_mode)
        return header

    def _create_monitoring_dashboard(self) -> MonitoringDashboard:
        dashboard = MonitoringDashboard()
        self.device_card = dashboard.device_card
        self.model_label = dashboard.model_label
        self.version_label = dashboard.version_label
        self.uptime_label = dashboard.uptime_label
        self.cpu_metric = dashboard.cpu_metric
        self.cpu_label = dashboard.cpu_label
        self.cpu_progress = dashboard.cpu_progress
        self.ram_metric = dashboard.ram_metric
        self.ram_label = dashboard.ram_label
        self.ram_progress = dashboard.ram_progress
        self.internet_connections_container = dashboard.internet_connections_container
        self.internet_connections_layout = dashboard.internet_connections_layout
        self.wifi_networks_container = dashboard.wifi_networks_container
        self.wifi_networks_layout = dashboard.wifi_networks_layout
        self.ports_container = dashboard.ports_container
        self.ports_layout = dashboard.ports_layout
        self.internet_connection_cards: dict[str, ConnectionCard] = {}
        self.internet_connection_empty_label: QLabel | None = None
        self.port_cards: dict[str, PortCard] = {}
        return dashboard

    def _create_workspace_tabs(self, dashboard_scroll: QWidget) -> None:
        self.tabs = QTabWidget()
        # Let the workspace pages shrink below their shared size hint so they
        # cannot overlap the header on shorter windows. Their scrollers handle
        # content that does not fit in the remaining height.
        self.tabs.setSizePolicy(self.tabs.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Ignored)

        self.internet_tab = InternetTab()
        self.internet_tab.priorities_changed.connect(self.internet_priorities_changed)
        self.internet_tab.interface_state_change_requested.connect(
            self.change_connection_interface_state
        )
        self.internet_tab.interface_reconnect_requested.connect(self.reconnect_connection_interface)
        self.internet_tab.interface_settings_change_requested.connect(
            self.change_connection_interface_settings
        )
        self.internet_tab.connection_delete_requested.connect(self.delete_internet_connection)
        self.internet_tab.connection_protocol_change_requested.connect(
            self.change_cable_connection_protocol
        )
        self.internet_tab.connection_creation_requested.connect(self.open_connection_creation)

        self.clients_tab = ClientsTab()
        self.clients_tab.refresh_requested.connect(self.refresh_selected_router)
        self.clients_tab.interface_state_change_requested.connect(
            self.change_network_interfaces_state
        )
        self.clients_tab.wifi_access_change_requested.connect(self.change_wifi_client_access)
        self.clients_tab.message_requested.connect(
            lambda message: self.statusBar().showMessage(
                str(message),
                3000,
            )
        )
        self.wifi_tab = WiFiSettingsTab()
        self.wifi_tab.create_requested.connect(self.open_wifi_network_creation)
        self.wifi_tab.edit_requested.connect(self.open_wifi_network_edit)
        self.wifi_tab.state_change_requested.connect(self.change_network_interfaces_state)
        self.wifi_tab.delete_requested.connect(self.delete_wifi_network)
        self.journal_tab = JournalTab()
        self.journal_tab.refresh_requested.connect(self.refresh_system_log)
        self.journal_tab.message_requested.connect(
            lambda message: self.statusBar().showMessage(
                str(message),
                5000,
            )
        )
        self.settings_tab = self.create_settings_tab()

        self.tab_titles = list(self.TAB_TITLES)
        self.connected_tab_widgets = [
            dashboard_scroll,
            self.internet_tab,
            self.wifi_tab,
            self.clients_tab,
            self.settings_tab,
            self.journal_tab,
        ]
        self.fleet_overview = FleetOverview()
        self.fleet_overview.connect_requested.connect(self.connect_selected_router)
        self.fleet_overview.add_requested.connect(self.open_add_router_dialog)
        self.disconnected_tab_widgets = [
            (
                self.settings_tab
                if title == "Настройки"
                else self.fleet_overview
                if title == self.TAB_TITLES[0]
                else self.create_router_disconnected_page()
            )
            for title in self.tab_titles
        ]

        # Страницы вкладок никогда не извлекаются из QTabWidget. Для каждой
        # вкладки создаётся постоянный контейнер, а при смене роутера внутри
        # него переключается только рабочее или офлайн-содержимое. Это не
        # позволяет Windows на мгновение превратить снятую страницу в
        # отдельное системное окно с кнопками □ и ×.
        self.tab_page_containers: list[QWidget] = []
        self.tab_page_stacks: list[QStackedLayout] = []
        for title, connected_page, disconnected_page in zip(
            self.tab_titles,
            self.connected_tab_widgets,
            self.disconnected_tab_widgets,
            strict=False,
        ):
            container = QWidget()
            stack = QStackedLayout(container)
            stack.setContentsMargins(0, 0, 0, 0)
            stack.addWidget(connected_page)
            if disconnected_page is not connected_page:
                stack.addWidget(disconnected_page)
            stack.setCurrentWidget(disconnected_page)
            self.tab_page_containers.append(container)
            self.tab_page_stacks.append(stack)
            self.tabs.addTab(container, title)

        self.configure_journal_corner_tab()
        self.tabs.currentChanged.connect(self.current_tab_changed)

        self.router_content_is_connected = False

    def connect_signals(self) -> None:
        self.connect_button.clicked.connect(self.connect_selected_router)
        self.disconnect_button.clicked.connect(self.disconnect_selected_router)
        self.refresh_button.clicked.connect(self.refresh_all_routers)
        self.auto_refresh_checkbox.toggled.connect(self.toggle_auto_refresh)
        self.reachability_checkbox.toggled.connect(self.toggle_reachability_checks)
        self.refresh_interval_combo.currentTextChanged.connect(self.change_refresh_interval)
        self.add_button.clicked.connect(self.open_add_router_dialog)
        self.edit_button.clicked.connect(self.open_edit_router_dialog)
        self.delete_button.clicked.connect(self.delete_selected_router)
        self.router_list.currentItemChanged.connect(self.router_selected)
        self.router_list.router_order_changed.connect(self.save_router_order)
        self.search_input.textChanged.connect(self.filter_routers)

    def toggle_workspace_theme(self) -> None:
        mode = "night" if web_mode() else "web"
        apply_application_theme(QApplication.instance(), mode)
        self.workspace.update_mode(mode)
        # QSettings flushes on its own; do not wait for a file lock on click.
        self.settings.setValue("workspace/appearance", mode)

    def create_router_disconnected_page(
        self,
    ) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(
            18,
            18,
            18,
            18,
        )
        layout.setSpacing(0)

        label = QLabel("Роутер не подключён")
        label.setObjectName("routerDisconnectedLabel")
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        layout.addWidget(
            label,
            0,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
        )
        layout.addStretch()

        return page

    def set_router_content_connected(
        self,
        connected: bool,
    ) -> None:
        """
        Физически заменяет страницы всех вкладок.

        При отключении рабочие виджеты отсутствуют в QTabWidget,
        поэтому они не могут остаться видимыми.
        """
        if not hasattr(self, "tab_page_stacks"):
            return

        connected = bool(connected)
        if hasattr(self, "update_settings_connection_state"):
            self.update_settings_connection_state(connected)

        desired_widgets = self.connected_tab_widgets if connected else self.disconnected_tab_widgets
        if getattr(self, "router_content_is_connected", None) is connected and all(
            stack.currentWidget() is widget
            for stack, widget in zip(
                self.tab_page_stacks,
                desired_widgets,
                strict=False,
            )
        ):
            return

        current_index = self.tabs.currentIndex()
        tabs_blocker = QSignalBlocker(self.tabs)
        self.tabs.setUpdatesEnabled(False)
        try:
            for stack, widget in zip(
                self.tab_page_stacks,
                desired_widgets,
                strict=False,
            ):
                if stack.currentWidget() is not widget:
                    stack.setCurrentWidget(widget)

            if 0 <= current_index < self.tabs.count():
                self.tabs.setCurrentIndex(current_index)
        finally:
            del tabs_blocker
            self.tabs.setUpdatesEnabled(True)

        self.router_content_is_connected = connected
        self.tabs.updateGeometry()
        self.tabs.update()

    def create_dashboard_card(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        return create_dashboard_card(title)

    # Saved profiles, roster visibility and reachability

    def load_routers(self) -> None:
        return self.roster_controller.load_routers()

    def display_routers(self, routers: list[dict], selected_router_id: int | None = None) -> None:
        return self.roster_controller.display_routers(routers, selected_router_id)

    def filter_routers(self, search_text: str) -> None:
        return self.roster_controller.filter_routers(search_text)

    def save_router_order(self, router_ids: list[int]) -> None:
        return self.roster_controller.save_router_order(router_ids)

    def get_selected_router_id(
        self,
    ) -> int | None:
        current_item = self.router_list.currentItem()

        if current_item is None:
            return None

        return current_item.data(self.ROUTER_ID_ROLE)

    def select_router_by_id(self, router_id: int) -> None:
        item = self.router_items_by_id.get(router_id)
        if item is not None:
            self.router_list.setCurrentItem(item)

    def open_add_router_dialog(self) -> None:
        return self.roster_controller.open_add_router_dialog()

    def open_edit_router_dialog(self) -> None:
        return self.roster_controller.open_edit_router_dialog()

    def delete_selected_router(self) -> None:
        return self.roster_controller.delete_selected_router()

    def router_selected(
        self,
        current: QListWidgetItem | None,
        previous: QListWidgetItem | None,
        *,
        persist_selection: bool = True,
    ) -> None:
        return self.roster_controller.router_selected(
            current, previous, persist_selection=persist_selection
        )

    def saved_router_selection(self) -> int | None:
        return self.roster_controller.saved_router_selection()

    def set_router_monitor_ui_state(self, state: str) -> None:
        return self.roster_controller.set_router_monitor_ui_state(state)

    def _router_is_busy(
        self,
        router_id: int | None,
    ) -> bool:
        if router_id is None:
            return False

        normalized = int(router_id)
        return normalized in self.router_monitors or normalized in self.stopping_router_monitors

    def router_monitor_ui_state(
        self,
        router_id: int | None,
    ) -> str:
        if router_id is None:
            return "none"
        normalized = int(router_id)

        if normalized in self.stopping_router_monitors:
            return "disconnected"

        if normalized not in self.router_monitors:
            return "disconnected"

        result = self.last_monitor_results.get(normalized)

        if result is None:
            return "connecting"

        if bool(getattr(result, "success", False)):
            return "connected"

        if (
            str(getattr(result, "connection_state", "") or "").strip().lower()
            == "authentication_required"
        ):
            return "authentication_required"

        if bool(
            getattr(
                result,
                "transient_failure_suppressed",
                False,
            )
        ):
            connection_state = str(getattr(result, "connection_state", "") or "").strip().lower()
            return "retrying" if connection_state == "retrying" else "unstable"

        return "reconnecting"

    def _update_router_management_actions(self) -> None:
        return self.roster_controller._update_router_management_actions()

    def _update_global_router_actions(self) -> None:
        return self.roster_controller._update_global_router_actions()

    def update_fleet_overview(self):
        return self.roster_controller.update_fleet_overview()

    @staticmethod
    def router_status_state(
        state: bool | None,
        *,
        checks_enabled: bool = True,
    ) -> str:
        if not checks_enabled:
            return "unknown"
        if state is True:
            return "online"

        if state is False:
            return "offline"

        return "checking" if checks_enabled else "unknown"

    @Slot(int, int, bool, str)
    def router_observation(self, rid, generation, online, address):
        if self.router_status_worker.is_current(rid, generation):
            if rid not in self.stale_router_reachability:
                self.availability_controller.observe(rid, online, address)
            self.router_connection_controller.reachability_changed(rid, online, address)

    @Slot(int, int, bool)
    def router_freshness_changed(self, rid: int, generation: int, stale: bool) -> None:
        if not self.router_status_worker.is_current(rid, generation):
            return
        was_stale = rid in self.stale_router_reachability
        if stale == was_stale:
            return
        if stale:
            self.stale_router_reachability.add(rid)
            self.availability_controller.mark_stale(rid)
        else:
            self.stale_router_reachability.discard(rid)
        self.update_router_item_status(rid, self.router_reachability.get(rid))

    def router_reachability_changed(
        self,
        router_id: int,
        is_online: bool,
        checked_address: str,
    ) -> None:
        self.router_connection_controller.reachability_changed(
            router_id, is_online, checked_address
        )
        self.update_fleet_overview()

    def set_router_item_disconnected(self, router_id: int) -> None:
        return self.roster_controller.set_router_item_disconnected(router_id)

    def update_router_item_status(self, router_id: int, is_online: bool | None) -> None:
        return self.roster_controller.update_router_item_status(router_id, is_online)

    def persist_router_monitor_status(self, *, router_id: int, is_online: bool) -> None:
        return self.roster_controller.persist_router_monitor_status(
            router_id=router_id, is_online=is_online
        )

    # Persistent sessions and worker slots

    def router_is_fully_connected(
        self,
        router_id: int | None,
    ) -> bool:
        result = self.connection_results.get(router_id) if router_id is not None else None
        return bool(
            router_id is not None
            and router_id in self.router_monitors
            and result is not None
            and getattr(result, "success", False)
        )

    def toggle_auto_refresh(
        self,
        enabled: bool,
    ) -> None:
        self.router_connection_controller.toggle_auto_refresh(enabled)

    def toggle_reachability_checks(
        self,
        enabled: bool,
    ) -> None:
        self.stale_router_reachability.clear()
        self.availability_controller.set_enabled(enabled)
        self.router_connection_controller.toggle_reachability_checks(enabled)

    def change_refresh_interval(
        self,
        interval_name: str,
    ) -> None:
        self.router_connection_controller.change_refresh_interval(interval_name)

    def refresh_all_routers(
        self,
        checked: bool = False,
        *,
        announce: bool = True,
    ) -> None:
        self.router_connection_controller.refresh_all(
            checked,
            announce=announce,
        )

    def refresh_selected_router(self) -> None:
        self.router_connection_controller.refresh_selected()

    def connect_selected_router(self) -> None:
        self.router_connection_controller.connect_selected()

    def connection_completed(
        self,
        router_id: int,
        result,
    ) -> None:
        self.router_connection_controller.connection_completed(
            router_id,
            result,
        )

    def disconnect_selected_router(self) -> None:
        self.router_connection_controller.disconnect_selected()

    def monitor_stopped(
        self,
        router_id: int,
    ) -> None:
        self.router_connection_controller.monitor_stopped(router_id)

    def router_monitor_finished(
        self,
        router_id: int,
        monitor: object,
    ) -> None:
        self.router_connection_controller.monitor_finished(
            router_id,
            monitor,
        )

    # Dashboard projection, card helpers and USB entry point

    def show_router_information(self, router: dict, *, preserve_live_content: bool = False) -> None:
        return show_router_information(self, router, preserve_live_content=preserve_live_content)

    def clear_router_state(self) -> None:
        return self.dashboard_presenter.clear_router_state()

    def clear_live_information(self) -> None:
        return self.dashboard_presenter.clear_live_information()

    def clear_router_information(self) -> None:
        return self.dashboard_presenter.clear_router_information()

    def show_connection_result(self, result) -> None:
        return self.dashboard_presenter.show_connection_result(result)

    def show_ports(self, ports: list[dict] | None) -> None:
        return self.dashboard_presenter.show_ports(ports)

    def show_wifi_networks(self, networks: list[dict] | None) -> None:
        return self.dashboard_presenter.show_wifi_networks(networks)

    def show_internet_connections(self, connections: list[dict] | None) -> None:
        return self.dashboard_presenter.show_internet_connections(connections)

    def clear_port_cards(self) -> None:
        return self.dashboard_presenter.clear_port_cards()

    def clear_wifi_network_cards(self) -> None:
        return self.dashboard_presenter.clear_wifi_network_cards()

    def clear_internet_connection_cards(self) -> None:
        return self.dashboard_presenter.clear_internet_connection_cards()

    def show_empty_internet_state(self, message: str) -> None:
        return self.dashboard_presenter.show_empty_internet_state(message)

    @staticmethod
    def percentage_value(value: str | None) -> int:
        return percentage_value(value)

    @staticmethod
    def normalized_traffic_speed(value: object) -> float:
        return normalized_traffic_speed(value)

    def connection_history(self, router_id: int, interface_id: str) -> TrafficHistory:
        return self.dashboard_presenter.connection_history(router_id, interface_id)

    def clear_router_traffic_history(self, router_id: int) -> None:
        return self.dashboard_presenter.clear_router_traffic_history(router_id)

    @staticmethod
    def compatibility_feature_state(result: object, feature_key: str) -> str:
        return compatibility_feature_state(result, feature_key)

    @staticmethod
    def _format_connection_method(value: object) -> str:
        return _format_connection_method(value)

    def open_usb_smb_manager(
        self,
        device: dict,
    ) -> None:
        router_id = self.get_selected_router_id()

        if router_id is None:
            return

        router = self.database.get_router(router_id)

        if not router:
            QMessageBox.warning(
                self,
                "Роутер не найден",
                "Не удалось получить параметры роутера.",
            )
            return

        local_ip = str(router.get("local_ip") or "").strip()

        if not local_ip:
            QMessageBox.warning(
                self,
                "Нет локального адреса",
                ("Для SMB-доступа у роутера должен быть указан локальный IP-адрес."),
            )
            return

        dialog = self.smb_file_managers.get(router_id)

        if dialog is None:
            dialog = SmbFileManagerDialog(
                router_id=router_id,
                host=local_ip,
                device=device,
                parent=self,
            )
            dialog.finished.connect(
                lambda _result, rid=router_id: self.smb_file_managers.pop(
                    rid,
                    None,
                )
            )
            self.smb_file_managers[router_id] = dialog

        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    # Journal, Settings and diagnostics

    def configure_journal_corner_tab(self) -> None:
        self.journal_tab_index = self.tab_titles.index("Журнал")
        self.tabs.setTabVisible(self.journal_tab_index, False)

        self.journal_tab_button = QPushButton(
            "Журнал",
            self.tabs,
        )
        self.journal_tab_button.setObjectName("journalCornerTab")
        self.journal_tab_button.setCheckable(True)
        self.journal_tab_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.journal_tab_button.setToolTip("Открыть журнал роутера")
        self.journal_tab_button.clicked.connect(self.open_journal_tab)

        corner = QWidget(self.tabs)
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(0, 0, 0, 0)
        corner_layout.setSpacing(0)
        corner_layout.addWidget(self.journal_tab_button)
        self.tabs.setCornerWidget(
            corner,
            Qt.Corner.TopRightCorner,
        )

    def open_journal_tab(self) -> None:
        self.journal_tab_button.setChecked(True)
        self.tabs.setCurrentIndex(self.journal_tab_index)

    def current_tab_changed(self, index: int) -> None:
        if not 0 <= int(index) < len(self.tab_titles):
            return

        journal_selected = self.tab_titles[int(index)] == "Журнал"
        self.journal_tab_button.setChecked(journal_selected)
        if not journal_selected:
            return
        self.load_current_journal_if_needed()

    def load_current_journal_if_needed(self) -> None:
        router_id = self.get_selected_router_id()
        if router_id is None or not self.router_is_fully_connected(router_id):
            return
        self.journal_tab.set_router(router_id)
        if self.journal_tab.needs_initial_load():
            self.journal_tab.request_refresh()

    def refresh_system_log(self, max_lines: int = 500) -> None:
        router_id = self.get_selected_router_id()
        monitor = self.router_monitors.get(router_id) if router_id is not None else None
        if router_id is None or monitor is None or not self.router_is_fully_connected(router_id):
            self.journal_tab.set_error("Сначала подключитесь к выбранному роутеру.")
            return
        self.journal_tab.set_loading(True)
        monitor.request_system_log(int(max_lines))

    def system_log_completed(
        self,
        router_id: int,
        success: bool,
        message: str,
        entries: object,
    ) -> None:
        if int(router_id) != self.get_selected_router_id():
            return
        if success:
            normalized = list(entries) if isinstance(entries, list) else []
            self.journal_tab.set_entries(
                normalized,
                message=message,
            )
            self.statusBar().showMessage(message, 3000)
            return
        self.journal_tab.set_error(message)
        self.statusBar().showMessage(message, 5000)

    def create_settings_tab(self) -> QWidget:
        """Совместимый фасад контроллера вкладки настроек."""
        return self.settings_tab_controller.create_settings_tab()

    def update_settings_connection_state(
        self,
        connected: bool,
    ) -> None:
        """Совместимый фасад контроллера вкладки настроек."""
        self.settings_tab_controller.update_settings_connection_state(
            connected=connected,
        )

    def update_settings_router_profile(self, result: object) -> None:
        """Совместимый фасад контроллера вкладки настроек."""
        self.settings_tab_controller.update_settings_router_profile(
            result=result,
        )

    def _apply_settings_compatibility_style(
        self,
        support_mode: str,
    ) -> None:
        """Совместимый фасад контроллера вкладки настроек."""
        self.settings_tab_controller._apply_settings_compatibility_style(
            support_mode=support_mode,
        )

    def developer_mode_changed(
        self,
        enabled: bool,
    ) -> None:
        """Совместимый фасад контроллера вкладки настроек."""
        self.settings_tab_controller.developer_mode_changed(
            enabled=enabled,
        )

    def sync_developer_mode_for_selected_router(
        self,
    ) -> None:
        """Совместимый фасад контроллера вкладки настроек."""
        self.settings_tab_controller.sync_developer_mode_for_selected_router()

    def disable_developer_mode_for_router(
        self,
        router_id: int,
    ) -> None:
        # Отключение HTTP-сессии не выключает режим разработчика.
        # Это необходимо для создания офлайн-диагностики.
        """Совместимый фасад контроллера вкладки настроек."""
        self.settings_tab_controller.disable_developer_mode_for_router(
            router_id=router_id,
        )

    def update_diagnostic_controls(self) -> None:
        return self.diagnostics_controller.update_diagnostic_controls()

    def open_firmware_catalog(self) -> None:
        return self.diagnostics_controller.open_firmware_catalog()

    def inspect_firmware(self) -> None:
        return self.diagnostics_controller.inspect_firmware()

    def compare_firmwares(self) -> None:
        return self.diagnostics_controller.compare_firmwares()

    def check_firmware_for_selected_router(self) -> None:
        return self.diagnostics_controller.check_firmware_for_selected_router()

    def firmware_inspection_progress(self, percentage: int, message: str) -> None:
        return self.diagnostics_controller.firmware_inspection_progress(percentage, message)

    def firmware_inspection_completed(self, result: object) -> None:
        return self.diagnostics_controller.firmware_inspection_completed(result)

    def firmware_comparison_completed(self, result: object) -> None:
        return self.diagnostics_controller.firmware_comparison_completed(result)

    def firmware_router_check_completed(self, result: object) -> None:
        return self.diagnostics_controller.firmware_router_check_completed(result)

    def firmware_inspection_failed(self, message: str) -> None:
        return self.diagnostics_controller.firmware_inspection_failed(message)

    def firmware_inspection_cancelled(self) -> None:
        return self.diagnostics_controller.firmware_inspection_cancelled()

    def firmware_inspection_finished(self) -> None:
        return self.diagnostics_controller.firmware_inspection_finished()

    def diagnostic_application_settings(self) -> dict[str, object]:
        return self.diagnostics_controller.diagnostic_application_settings()

    def create_diagnostic_archive(self) -> None:
        return self.diagnostics_controller.create_diagnostic_archive()

    def clear_diagnostic_data(self) -> None:
        return self.diagnostics_controller.clear_diagnostic_data()

    def diagnostic_action_completed(
        self, router_id: int, action: str, success: bool, message: str
    ) -> None:
        return self.diagnostics_controller.diagnostic_action_completed(
            router_id, action, success, message
        )

    # Network operation façade, receiving Qt signals on the window thread

    def open_wifi_network_creation(self) -> None:
        return self.wifi_actions_controller.open_wifi_network_creation()

    def open_wifi_network_edit(self, network: object) -> None:
        return self.wifi_actions_controller.open_wifi_network_edit(network)

    def delete_wifi_network(self, network: object) -> None:
        return self.wifi_actions_controller.delete_wifi_network(network)

    _wifi_network_interfaces = staticmethod(wifi_interfaces)

    def change_wifi_client_access(self, client: object, allowed: bool) -> None:
        return self.wifi_actions_controller.change_wifi_client_access(client, allowed)

    def wifi_network_action_completed(
        self, router_id: int, operation: str, success: bool, message: str, details: object
    ) -> None:
        return self.wifi_actions_controller.wifi_network_action_completed(
            router_id, operation, success, message, details
        )

    def wifi_client_access_completed(
        self, router_id: int, mac: str, success: bool, message: str, details: object
    ) -> None:
        return self.wifi_actions_controller.wifi_client_access_completed(
            router_id, mac, success, message, details
        )

    def change_network_interfaces_state(
        self, network_or_interfaces: object, display_name: str, enabled: bool
    ) -> None:
        return self.interface_actions_controller.change_network_interfaces_state(
            network_or_interfaces, display_name, enabled
        )

    def change_connection_interface_state(
        self, interface_id: str, interface_name: str, enabled: bool
    ) -> None:
        return self.interface_actions_controller.change_connection_interface_state(
            interface_id, interface_name, enabled
        )

    def interface_action_completed(
        self, router_id: int, interface_id: str, success: bool, message: str
    ) -> None:
        return self.interface_actions_controller.interface_action_completed(
            router_id, interface_id, success, message
        )

    @staticmethod
    def cable_creation_options_from_result(
        result: object,
    ) -> dict:
        creation_options = getattr(
            result,
            "creation_options",
            None,
        )

        if not isinstance(creation_options, dict):
            return {}

        cable_options = creation_options.get("ethernet.cable")

        if not isinstance(cable_options, dict):
            cable_options = creation_options.get(
                "ethernet.ipoe",
                {},
            )

        return dict(cable_options) if isinstance(cable_options, dict) else {}

    def update_active_cable_dialog(self, router_id: int, result: object) -> None:
        return self.interface_actions_controller.update_active_cable_dialog(router_id, result)

    @staticmethod
    def wireless_isp_creation_options_from_result(
        result: object,
    ) -> dict:
        creation_options = getattr(
            result,
            "creation_options",
            None,
        )

        if not isinstance(creation_options, dict):
            return {}

        options = creation_options.get(
            "wireless_isp",
            {},
        )
        return dict(options) if isinstance(options, dict) else {}

    def update_active_wireless_isp_dialog(self, router_id: int, result: object) -> None:
        return self.interface_actions_controller.update_active_wireless_isp_dialog(
            router_id, result
        )

    def wireless_scan_completed(
        self, router_id: int, band: str, success: bool, message: str, networks: object
    ) -> None:
        return self.interface_actions_controller.wireless_scan_completed(
            router_id, band, success, message, networks
        )

    def open_connection_creation(
        self,
        connection_type: str,
        connection_title: str,
    ) -> None:
        InternetActionsController(self).open_connection_creation(
            connection_type,
            connection_title,
        )

    def connection_creation_completed(
        self, router_id: int, connection_type: str, success: bool, message: str, details: object
    ) -> None:
        return self.interface_actions_controller.connection_creation_completed(
            router_id, connection_type, success, message, details
        )

    def change_cable_connection_protocol(
        self,
        interface_id: str,
        interface_name: str,
        connection: object,
    ) -> None:
        InternetActionsController(self).change_cable_connection_protocol(
            interface_id,
            interface_name,
            connection,
        )

    def connection_protocol_change_completed(
        self, router_id: int, interface_id: str, success: bool, message: str, details: object
    ) -> None:
        return self.interface_actions_controller.connection_protocol_change_completed(
            router_id, interface_id, success, message, details
        )

    def delete_internet_connection(
        self,
        interface_id: str,
        interface_name: str,
        connection: object,
    ) -> None:
        InternetActionsController(self).delete_internet_connection(
            interface_id,
            interface_name,
            connection,
        )

    def connection_delete_completed(
        self, router_id: int, interface_id: str, success: bool, message: str, details: object
    ) -> None:
        return self.interface_actions_controller.connection_delete_completed(
            router_id, interface_id, success, message, details
        )

    def change_connection_interface_settings(
        self,
        interface_id: str,
        interface_name: str,
        settings: dict,
    ) -> None:
        InternetActionsController(self).change_connection_interface_settings(
            interface_id,
            interface_name,
            settings,
        )

    def interface_settings_completed(
        self, router_id: int, interface_id: str, success: bool, message: str
    ) -> None:
        return self.interface_actions_controller.interface_settings_completed(
            router_id, interface_id, success, message
        )

    def reconnect_connection_interface(self, interface_id: str, interface_name: str) -> None:
        return self.interface_actions_controller.reconnect_connection_interface(
            interface_id, interface_name
        )

    @Slot(int, str, bool, str)
    def interface_reconnect_completed(
        self, router_id: int, interface_id: str, success: bool, message: str
    ) -> None:
        sender = self.sender()
        if sender is None or sender is not self.router_monitors.get(router_id):
            return
        return self.interface_actions_controller.interface_reconnect_completed(
            router_id, interface_id, success, message
        )

    def internet_priorities_changed(self, priorities: dict) -> None:
        return self.interface_actions_controller.internet_priorities_changed(priorities)

    def internet_priorities_action_completed(
        self, router_id: int, success: bool, message: str, applied_priorities: object
    ) -> None:
        return self.interface_actions_controller.internet_priorities_action_completed(
            router_id, success, message, applied_priorities
        )

    def change_rescue_mode(self, mode: str) -> None:
        return self.rescue_mode_controller.change_rescue_mode(mode)

    def rescue_mode_action_completed(
        self, router_id: int, mode: str, success: bool, message: str, details: object
    ) -> None:
        return rescue_mode_action_completed(self, router_id, mode, success, message, details)

    def resolve_pending_rescue_mode(self, router_id: int, result: object) -> None:
        return self.rescue_mode_controller.resolve_pending_rescue_mode(router_id, result)

    def cancel_pending_rescue_mode(self, router_id: int) -> None:
        return self.rescue_mode_controller.cancel_pending_rescue_mode(router_id)

    # Nonblocking Qt shutdown

    def _shutdown_thread_candidates(self) -> list[object]:
        candidates = [
            self.router_status_worker,
            *self.router_monitors.values(),
            *self.stopping_router_monitors.values(),
        ]
        firmware_worker = getattr(
            self,
            "firmware_inspection_worker",
            None,
        )
        if firmware_worker is not None:
            candidates.append(firmware_worker)
        unique: list[object] = []
        seen: set[int] = set()

        for thread in candidates:
            identity = id(thread)

            if identity in seen:
                continue

            seen.add(identity)
            unique.append(thread)

        return unique

    @staticmethod
    def _thread_is_running(thread: object) -> bool:
        try:
            return bool(thread.isRunning())
        except RuntimeError:
            # QObject уже безопасно удалён через deleteLater().
            return False

    def _poll_shutdown_threads(self) -> None:
        if any(self._thread_is_running(thread) for thread in self._shutdown_threads):
            return

        self._shutdown_poll_timer.stop()
        self._shutdown_threads = []
        self._shutdown_ready = True
        QTimer.singleShot(
            0,
            self._finish_shutdown,
        )

    def _finish_shutdown(self) -> None:
        self.close()
        application = QApplication.instance()

        if application is not None:
            application.quit()

    def closeEvent(self, event) -> None:
        if self._shutdown_ready:
            event.accept()
            return

        event.ignore()

        if self._shutdown_in_progress:
            return

        self._shutdown_in_progress = True
        self.setEnabled(False)
        self.statusBar().showMessage("Завершение фоновых запросов...")

        # Окно исчезает сразу, а цикл Qt остаётся активным,
        # пока сетевые потоки не выйдут самостоятельно.
        self.hide()
        self._shutdown_threads = self._shutdown_thread_candidates()

        for thread in self._shutdown_threads:
            try:
                thread.stop()
            except RuntimeError:
                continue

        availability = getattr(self, "availability_controller", None)
        if availability is not None:
            availability.stop()
        self._shutdown_poll_timer.start()
        QTimer.singleShot(
            0,
            self._poll_shutdown_threads,
        )
