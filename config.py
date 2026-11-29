"""
Конфигурация приложения Bybit Realtime Chart
Содержит все настройки и константы
"""

import ssl
import certifi
import os
import platform

class Config:
    """Основная конфигурация приложения"""
    
    # Настройки Bybit
    SYMBOL = "BTCUSDT"          # Торговая пара
    TIMEFRAME = 15               # Таймфрейм в минутах
    MAX_CANDLES = 100           # Количество отображаемых свечей
    
    # WebSocket эндпоинты Bybit (пока используются как дефолт для спота;
    # в шаге 2 будут браться из market_mode.py)
    BYBIT_WS_MAIN = "wss://stream.bybit.com/v5/public/spot"
    BYBIT_WS_TESTNET = "wss://stream-testnet.bybit.com/v5/public/spot"
    BYBIT_REST_API = "https://api.bybit.com/v5/market"

    # Торговый режим по умолчанию при старте: "spot" или "futures"
    DEFAULT_MARKET_MODE = "spot"
    
    # Настройки Flask сервера
    FLASK_HOST = "0.0.0.0"
    FLASK_PORT = 5000
    FLASK_DEBUG = False         # Отключаем debug для корректного завершения
    SECRET_KEY = "bybit_realtime_chart_secret"
    
    # Настройки WebSocket клиента
    WS_PING_INTERVAL = 20       # Интервал ping в секундах
    WS_PING_TIMEOUT = 10        # Таймаут ping
    WS_RECONNECT_DELAY = 5      # Задержка переподключения
    WS_MAX_RETRIES = 5          # Максимальное число попыток
    
    # Настройки завершения
    SHUTDOWN_TIMEOUT = 5        # Таймаут ожидания завершения потоков
    
    # Настройки графика
    CHART_HEIGHT = 700
    CHART_TEMPLATE = "plotly_dark"
    ENABLE_SMA_5 = True         # Показывать SMA 5
    ENABLE_SMA_10 = True        # Показывать SMA 10

    # Параметры фильтра Калмана
    KALMAN_DELTA_T = 1.0         # интервал времени (соответствует 1 свече)
    KALMAN_Q_LEVEL = 0.05        # шум процесса для уровня
    KALMAN_Q_TREND = 0.005       # шум процесса для тренда
    KALMAN_R = 500.0             # шум измерения (примерно (100$)^2)

    # Параметры процесса Орнштейна-Уленбека
    OU_WINDOW = 200              # максимальная длина буфера спреда
    OU_MIN_OBS = 50              # минимальное количество наблюдений для оценки модели
    OU_ENTRY_Z = 3.0             # порог z-score для входа (абсолютное значение)
    OU_EXIT_Z = 0.5              # порог z-score для выхода (возврат к среднему)
    OU_STOP_Z = 4.5              # порог z-score для принудительного стоп-лосса
    OU_DELTA_T = 1.0             # интервал времени между свечами (обычно 1)

    # Комиссии Bybit (для расчёта издержек)
    DEMO_FEE_RATE_TAKER = 0.0006     # 0.06% — рыночный ордер (taker)
    DEMO_FEE_RATE_MAKER = 0.0002     # 0.02% — лимитный ордер (maker)

    # Параметры maker-исполнения входа
    DEMO_MAKER_ENABLED = True        # использовать лимитный вход
    DEMO_MAKER_OFFSET = 0.0001       # 0.01% отступ лимитки от текущей цены
    DEMO_MAKER_TIMEOUT_CANDLES = 10   # через сколько свечей отменить лимитку

    # Time-stop: максимальное время удержания позиции (0 = отключено)
    DEMO_MAX_POSITION_MINUTES = 60.0

    # Trailing-stop (на основе z-score)
    DEMO_TRAILING_ACTIVATION_Z = 0.6   # при |z| <= этого уровня включается слежение
    DEMO_TRAILING_REVERSAL_Z = 0.8     # откат |z| на эту величину от best → закрытие

    # Hard stop по цене: закрытие при движении против позиции на X%
    # 0 = отключено. Рекомендуется 0.005 (0.5%)
    DEMO_PRICE_STOP_PCT = 0.005

    # Trailing stop по цене: закрытие при откате от лучшей цены на X%
    # 0 = отключено. Рекомендуется 0.004 (0.4%)
    DEMO_PRICE_TRAILING_PCT = 0.006

    # Параметры демо-трейдера
    DEMO_INITIAL_BALANCE = 10000.0    # стартовый баланс в USDT
    DEMO_POSITION_SIZE_PCT = 0.1      # доля баланса на одну позицию (10%)
    DEMO_FEE_RATE = 0.0006            # комиссия за сторону (0.06%)
    DEMO_SLIPPAGE = 0.0001            # проскальзывание (0.01%)
    DEMO_ENTRY_Z = 3.0                # порог z-score для входа
    DEMO_EXIT_Z = 0.5                 # порог z-score для выхода
    DEMO_STOP_Z = 4.5                 # порог z-score для стоп-лосса

    DEMO_STATE_FILE = "demo_trader_state.json"
    
    # Цветовая схема
    COLORS = {
        "bullish": "#00ff88",    # Цвет бычьих свечей (зеленый)
        "bearish": "#ff4444",    # Цвет медвежьих свечей (красный)
        "sma_5": "#ffa500",      # Цвет SMA 5 (оранжевый)
        "sma_10": "#00bfff",     # Цвет SMA 10 (голубой)
        "background": "#1a1a2e",
        "surface": "#16213e",
        "text": "#ffffff",
        "grid": "rgba(255, 255, 255, 0.1)"
    }

    @staticmethod
    def create_ssl_context():
        """Создание SSL контекста с обработкой ошибок"""
        print("\n🔒 НАСТРОЙКА SSL КОНТЕКСТА")
        print(f"  ОС: {platform.system()} {platform.release()}")
        print(f"  Python: {platform.python_version()}")
        print(f"  certifi версия: {certifi.__version__}")
        print(f"  Путь к сертификатам certifi: {certifi.where()}")
        
        if os.path.exists(certifi.where()):
            print(f"  ✅ Файл сертификатов certifi существует")
        else:
            print(f"  ❌ Файл сертификатов certifi НЕ НАЙДЕН!")
        
        # Способ 1: Использовать сертификаты certifi
        try:
            ssl_context = ssl.create_default_context(cafile=certifi.where())
            print("  ✅ Способ 1: SSL контекст создан с использованием certifi")
            return ssl_context
        except Exception as e:
            print(f"  ⚠️ Способ 1 не сработал: {e}")
        
        # Способ 2: Использовать системные сертификаты
        try:
            ssl_context = ssl.create_default_context()
            ssl_context.load_default_certs()
            print("  ✅ Способ 2: SSL контекст создан с системными сертификатами")
            return ssl_context
        except Exception as e:
            print(f"  ⚠️ Способ 2 не сработал: {e}")
        
        # Способ 3: Незащищенный контекст
        print("\n  ⚠️ ВНИМАНИЕ! Используется НЕЗАЩИЩЕННЫЙ SSL контекст.")
        print("  ⚠️ Это приемлемо только для разработки/тестирования!")
        
        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
        
        print("  ✅ Способ 3: Создан незащищенный SSL контекст (для разработки)")
        return ssl_context
    
    @staticmethod
    def format_timeframe(timeframe_minutes):
        """Преобразование таймфрейма в формат Bybit"""
        if timeframe_minutes >= 60:
            return f"{timeframe_minutes // 60}H"
        elif timeframe_minutes >= 1:
            return f"{timeframe_minutes}"
        else:
            return "1"