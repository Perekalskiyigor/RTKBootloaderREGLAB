
import json
import logging
import threading
import time

from pathlib import Path
from opcua import Client, ua


# ============================================================
# НАСТРОЙКИ
# ============================================================

CONFIG_FILE = "confiINOPOLIS.json"

OPC_IN_URL = "opc.tcp://192.168.1.3:48010"
OPC_OUT_URL = "opc.tcp://127.0.0.1:4840"

RECONNECT_DELAY = 3

logger = logging.getLogger("RTKProviderInnopolis")


# ============================================================
# КОНФИГУРАЦИЯ ЛОГИРОВАНИЯ
# ============================================================

def setup_logging():

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(
                "OPC_Provider_Innopolis.log",
                encoding="utf-8"
            )
        ],
        force=True
    )

    # Служебные сообщения OPC UA не выводим
    logging.getLogger("opcua").setLevel(logging.ERROR)


# ============================================================
# ЗАГРУЗКА КОНФИГУРАЦИИ
# ============================================================

def load_config(config_path=CONFIG_FILE):

    path = Path(config_path)

    if not path.is_file():
        logger.error("Файл конфигурации не найден: %s", path)
        return None

    try:
        with path.open("r", encoding="utf-8") as file:
            config = json.load(file)

        if not isinstance(config, dict):
            raise ValueError("Конфигурация должна быть JSON-объектом")

        if not isinstance(config.get("tags"), list):
            raise ValueError("Отсутствует массив tags")

        if not config["tags"]:
            raise ValueError("Список tags пуст")

        provider = config.get("provider", {})
        interval = provider.get("poll_interval_ms", 1000)

        if not isinstance(interval, (int, float)) or interval <= 0:
            raise ValueError("poll_interval_ms должен быть больше 0")

        names = set()

        for tag in config["tags"]:

            for field in ("name", "node_id_in", "node_id_out"):
                if not isinstance(tag.get(field), str) or not tag[field]:
                    raise ValueError(
                        f"Некорректное поле {field}: {tag}"
                    )

            if tag["name"] in names:
                raise ValueError(
                    f"Повторяющийся тег: {tag['name']}"
                )

            names.add(tag["name"])

        logger.info(
            "Конфигурация загружена | Тегов: %s | Интервал: %s мс",
            len(config["tags"]),
            interval
        )

        return config

    except (OSError, ValueError, TypeError) as error:
        logger.error("Ошибка конфигурации: %s", error)
        return None


# ============================================================
# OPC MAPPER
# ============================================================

class OPCMapper:

    def __init__(self, config, url_in, url_out):

        self.config = config
        self.tags = config["tags"]

        self.url_in = url_in
        self.url_out = url_out

        self.interval = (
            config["provider"].get("poll_interval_ms", 1000) / 1000.0
        )

        # Общий буфер:
        # name -> (value, generation)
        self.shared_values = {}

        self.lock = threading.Lock()

        # Номер поколения подключения OPC IN.
        # Нужен, чтобы не использовать старые значения
        # после потери связи.
        self.input_generation = 0
        self.input_connected = False

        self.stop_event = threading.Event()
        self.threads = []

    # --------------------------------------------------------
    # ОЧИСТКА СОСТОЯНИЯ ВХОДА
    # --------------------------------------------------------

    def invalidate_input(self):

        with self.lock:
            self.input_connected = False
            self.shared_values.clear()

    # --------------------------------------------------------
    # ПОТОК ЧТЕНИЯ OPC IN
    # --------------------------------------------------------

    def read_incoming(self):

        previous_values = {}

        while not self.stop_event.is_set():

            client = Client(self.url_in)

            try:
                client.connect()

                logger.info(
                    "[OPC IN] Подключен: %s",
                    self.url_in
                )

                nodes = {}

                # Проверяем существование узлов
                for tag in self.tags:

                    name = tag["name"]
                    node_id = tag["node_id_in"]

                    try:
                        node = client.get_node(node_id)
                        actual_type = node.get_data_type_as_variant_type()

                        nodes[name] = node

                        logger.debug(
                            "[OPC IN] NODE OK | %s | %s | %s",
                            name,
                            node_id,
                            actual_type.name
                        )

                    except Exception as error:
                        logger.error(
                            "[OPC IN] NODE ERROR | %s | %s | %s",
                            name,
                            node_id,
                            error
                        )

                logger.info(
                    "[OPC IN] Узлов доступно: %s/%s",
                    len(nodes),
                    len(self.tags)
                )

                if len(nodes) != len(self.tags):
                    raise RuntimeError(
                        "Не все входящие OPC UA узлы доступны"
                    )

                # Каждое новое подключение получает новое поколение
                with self.lock:
                    self.input_generation += 1
                    generation = self.input_generation
                    self.shared_values.clear()
                    self.input_connected = True

                previous_values.clear()

                # Основной цикл чтения
                while not self.stop_event.is_set():

                    current_values = {}

                    for name, node in nodes.items():
                        value = node.get_value()
                        current_values[name] = value

                    # Публикуем только полностью прочитанный набор
                    with self.lock:
                        self.shared_values = {
                            name: (value, generation)
                            for name, value in current_values.items()
                        }

                    # Логирование после успешного чтения
                    for name, value in current_values.items():

                        if name not in previous_values:

                            logger.info(
                                "[OPC IN] INIT   | %-28s = %s",
                                name,
                                value
                            )

                        elif previous_values[name] != value:

                            logger.info(
                                "[OPC IN] CHANGE | %-28s | %s -> %s",
                                name,
                                previous_values[name],
                                value
                            )

                        previous_values[name] = value

                    self.stop_event.wait(self.interval)

            except Exception as error:

                if not self.stop_event.is_set():
                    logger.error(
                        "[OPC IN] Ошибка соединения/чтения: %s",
                        error
                    )

            finally:

                self.invalidate_input()

                try:
                    client.disconnect()
                except Exception:
                    pass

            if not self.stop_event.is_set():

                logger.warning(
                    "[OPC IN] Повторное подключение через %s сек",
                    RECONNECT_DELAY
                )

                self.stop_event.wait(RECONNECT_DELAY)

    # --------------------------------------------------------
    # ПОТОК ЗАПИСИ OPC OUT
    # --------------------------------------------------------

    def write_outgoing(self):

        while not self.stop_event.is_set():

            client = Client(self.url_out)

            try:
                client.connect()

                logger.info(
                    "[OPC OUT] Подключен: %s",
                    self.url_out
                )

                nodes = {}
                node_types = {}

                # Проверяем узлы и реальные типы данных
                for tag in self.tags:

                    name = tag["name"]
                    node_id = tag["node_id_out"]

                    try:
                        node = client.get_node(node_id)

                        actual_type = (
                            node.get_data_type_as_variant_type()
                        )

                        nodes[name] = node
                        node_types[name] = actual_type

                        logger.debug(
                            "[OPC OUT] NODE OK | %s | %s | %s",
                            name,
                            node_id,
                            actual_type.name
                        )

                    except Exception as error:

                        logger.error(
                            "[OPC OUT] NODE ERROR | %s | %s | %s",
                            name,
                            node_id,
                            error
                        )

                logger.info(
                    "[OPC OUT] Узлов доступно: %s/%s",
                    len(nodes),
                    len(self.tags)
                )

                if len(nodes) != len(self.tags):
                    raise RuntimeError(
                        "Не все исходящие OPC UA узлы доступны"
                    )

                # Последние успешно записанные значения.
                # При переподключении сбрасываются.
                previous_written = {}

                last_generation = None

                while not self.stop_event.is_set():

                    with self.lock:

                        connected = self.input_connected
                        generation = self.input_generation

                        values = self.shared_values.copy()

                    # Если OPC IN отключён — ничего не пишем
                    if not connected or not values:

                        self.stop_event.wait(self.interval)
                        continue

                    # После переподключения входа
                    # принудительно обновляем все значения
                    if generation != last_generation:

                        previous_written.clear()
                        last_generation = generation

                        logger.info(
                            "[OPC OUT] Новое поколение данных IN: %s",
                            generation
                        )

                    for tag in self.tags:

                        if self.stop_event.is_set():
                            break

                        name = tag["name"]

                        if name not in values:
                            continue

                        raw_value, value_generation = values[name]

                        # Не используем значения старого подключения
                        if value_generation != generation:
                            continue

                        try:

                            variant_type = node_types[name]

                            # Преобразование в реальный тип
                            if variant_type == ua.VariantType.Boolean:
                                value = bool(raw_value)

                            elif variant_type in (
                                ua.VariantType.Float,
                                ua.VariantType.Double
                            ):
                                value = float(raw_value)

                            else:
                                value = int(raw_value)

                            # Не записываем одинаковые значения
                            if (
                                name in previous_written
                                and previous_written[name] == value
                            ):
                                continue

                            # Повторно проверяем актуальность входа
                            with self.lock:
                                valid = (
                                    self.input_connected
                                    and self.input_generation == generation
                                )

                            if not valid:
                                break

                            variant = ua.Variant(
                                value,
                                variant_type
                            )

                            data_value = ua.DataValue(variant)

                            nodes[name].set_value(data_value)

                            # Логируем только успешную запись
                            if name not in previous_written:

                                logger.info(
                                    "[OPC OUT] INIT   | %-28s = %s",
                                    name,
                                    value
                                )

                            else:

                                logger.info(
                                    "[OPC OUT] CHANGE | %-28s | %s -> %s",
                                    name,
                                    previous_written[name],
                                    value
                                )

                            previous_written[name] = value

                        except (
                            ValueError,
                            TypeError,
                            OverflowError
                        ) as error:

                            logger.error(
                                "[OPC OUT] DATA ERROR | %s | %s",
                                name,
                                error
                            )

                        except Exception as error:

                            logger.error(
                                "[OPC OUT] WRITE ERROR | %s | %s",
                                name,
                                error
                            )

                            raise

                    self.stop_event.wait(self.interval)

            except Exception as error:

                if not self.stop_event.is_set():

                    logger.error(
                        "[OPC OUT] Ошибка соединения/записи: %s",
                        error
                    )

            finally:

                try:
                    client.disconnect()
                except Exception:
                    pass

            if not self.stop_event.is_set():

                logger.warning(
                    "[OPC OUT] Повторное подключение через %s сек",
                    RECONNECT_DELAY
                )

                self.stop_event.wait(RECONNECT_DELAY)

    # --------------------------------------------------------
    # ЗАПУСК
    # --------------------------------------------------------

    def start(self):

        if any(thread.is_alive() for thread in self.threads):
            logger.warning("OPC Mapper уже запущен")
            return

        self.stop_event.clear()

        self.threads = [
            threading.Thread(
                target=self.read_incoming,
                name="OPC_IN",
                daemon=True
            ),
            threading.Thread(
                target=self.write_outgoing,
                name="OPC_OUT",
                daemon=True
            )
        ]

        for thread in self.threads:
            thread.start()

        logger.info("OPC Mapper запущен")

    # --------------------------------------------------------
    # ОСТАНОВКА
    # --------------------------------------------------------

    def stop(self):

        logger.info("Остановка OPC Mapper...")

        self.stop_event.set()

        for thread in self.threads:
            thread.join(timeout=10)

        self.invalidate_input()

        logger.info("OPC Mapper остановлен")


# ============================================================
# MAIN
# ============================================================

def main():

    setup_logging()

    config = load_config()

    if config is None:
        return

    mapper = OPCMapper(
        config=config,
        url_in=OPC_IN_URL,
        url_out=OPC_OUT_URL
    )

    try:

        mapper.start()

        while True:
            time.sleep(1)

    except KeyboardInterrupt:
        logger.info("Получен сигнал остановки")

    finally:
        mapper.stop()


if __name__ == "__main__":
    main()
