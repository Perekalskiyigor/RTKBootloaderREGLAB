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
OPC_3_URL = "opc.tcp://192.168.1.3:48010"
OPC_14_URL = "opc.tcp://192.168.1.14:4840"
RECONNECT_DELAY = 3

logger = logging.getLogger("RTKProviderInnopolis")


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler("OPC_Provider_Innopolis.log", encoding="utf-8")
        ],
        force=True
    )
    logging.getLogger("opcua").setLevel(logging.ERROR)


def load_config(config_path=CONFIG_FILE):
    path = Path(config_path)
    if not path.is_file():
        logger.error("Файл конфигурации не найден: %s", path)
        return None

    try:
        with path.open("r", encoding="utf-8") as file:
            config = json.load(file)

        if not isinstance(config, dict) or not config.get("tags"):
            raise ValueError("Некорректная структура конфигурации или пустой список tags")

        interval = config.get("provider", {}).get("poll_interval_ms", 1000)
        if not isinstance(interval, (int, float)) or interval <= 0:
            raise ValueError("poll_interval_ms должен быть больше 0")

        names = set()
        for tag in config["tags"]:
            for field in ("name", "node_id_in", "node_id_out"):
                if not isinstance(tag.get(field), str) or not tag[field]:
                    raise ValueError(f"Некорректное поле {field}: {tag}")

            access = tag.get("access", "r/w")
            if access not in ("r", "r/w"):
                raise ValueError(f"Некорректное поле access (ожидается 'r' или 'r/w'): {tag}")

            if tag["name"] in names:
                raise ValueError(f"Повторяющийся тег: {tag['name']}")
            names.add(tag["name"])

        logger.info("Конфигурация загружена | Тегов: %s | Интервал: %s мс", len(config["tags"]), interval)
        return config

    except (OSError, ValueError, TypeError) as error:
        logger.error("Ошибка конфигурации: %s", error)
        return None


def cast_value(raw_value, variant_type):
    if variant_type == ua.VariantType.Boolean:
        return bool(raw_value)
    if variant_type in (ua.VariantType.Float, ua.VariantType.Double):
        return float(raw_value)
    return int(raw_value)


class BidirectionalOPCMapper:

    def __init__(self, config, url_3, url_14):
        self.config = config
        self.tags = config["tags"]
        self.url_3 = url_3
        self.url_14 = url_14
        self.interval = config.get("provider", {}).get("poll_interval_ms", 1000) / 1000.0

        # Разделяем теги по направлению потока
        # r/w на 14 -> читаем с .3, пишем в .14
        self.tags_3_to_14 = [t for t in self.tags if t.get("access", "r/w") == "r/w"]
        # r на 14   -> читаем с .14, пишем в .3
        self.tags_14_to_3 = [t for t in self.tags if t.get("access") == "r"]

        self.lock = threading.Lock()

        # Буфер данных: .3 -> .14
        self.buf_3_to_14 = {}
        self.gen_3 = 0
        self.conn_3 = False

        # Буфер данных: .14 -> .3
        self.buf_14_to_3 = {}
        self.gen_14 = 0
        self.conn_14 = False

        self.stop_event = threading.Event()
        self.threads = []

    def _check_writable(self, node, tag_name, server_label):
        try:
            access_level = node.get_attribute(ua.AttributeIds.AccessLevel).Value.Value
            if not (access_level & ua.AccessLevel.CurrentWrite):
                logger.warning("[%s] Узел %s доступен только для чтения на сервере (запись отключена)", server_label, tag_name)
                return False
            return True
        except Exception:
            return True

    # --------------------------------------------------------
    # ПОТОК СЕРВЕРА 192.168.1.3 (читает r/w, пишет r)
    # --------------------------------------------------------
    def worker_3(self):
        prev_read = {}

        while not self.stop_event.is_set():
            client = Client(self.url_3)
            try:
                client.connect()
                logger.info("[OPC .3] Подключен: %s", self.url_3)

                read_nodes = {}
                write_nodes = {}
                write_types = {}

                for tag in self.tags_3_to_14:
                    node = client.get_node(tag["node_id_in"])
                    _ = node.get_data_type_as_variant_type()
                    read_nodes[tag["name"]] = node

                for tag in self.tags_14_to_3:
                    node = client.get_node(tag["node_id_in"])
                    vtype = node.get_data_type_as_variant_type()
                    if self._check_writable(node, tag["name"], "OPC .3"):
                        write_nodes[tag["name"]] = node
                        write_types[tag["name"]] = vtype

                with self.lock:
                    self.gen_3 += 1
                    current_gen = self.gen_3
                    self.buf_3_to_14.clear()
                    self.conn_3 = True

                prev_read.clear()
                prev_written = {}
                last_remote_gen = None

                while not self.stop_event.is_set():
                    # 1. Читаем теги для отправки на .14
                    current_values = {}
                    for name, node in read_nodes.items():
                        val = node.get_value()
                        current_values[name] = val

                    with self.lock:
                        self.buf_3_to_14 = {k: (v, current_gen) for k, v in current_values.items()}

                    for name, val in current_values.items():
                        if name not in prev_read:
                            logger.info("[OPC .3  READ ] INIT   | %-28s = %s", name, val)
                        elif prev_read[name] != val:
                            logger.info("[OPC .3  READ ] CHANGE | %-28s | %s -> %s", name, prev_read[name], val)
                        prev_read[name] = val

                    # 2. Пишем теги, пришедшие с .14
                    with self.lock:
                        r_conn = self.conn_14
                        r_gen = self.gen_14
                        incoming = self.buf_14_to_3.copy()

                    if r_conn and incoming:
                        if r_gen != last_remote_gen:
                            prev_written.clear()
                            last_remote_gen = r_gen

                        for name, node in write_nodes.items():
                            if name not in incoming:
                                continue
                            raw_val, val_gen = incoming[name]
                            if val_gen != r_gen:
                                continue

                            val = cast_value(raw_val, write_types[name])
                            if name in prev_written and prev_written[name] == val:
                                continue
                            
                            
                            try:
                                node.set_value(ua.DataValue(ua.Variant(val, write_types[name])))
                                if name not in prev_written:
                                    logger.info("[OPC .3  WRITE] INIT   | %-28s = %s", name, val)
                                else:
                                    logger.info("[OPC .3  WRITE] CHANGE | %-28s | %s -> %s", name, prev_written[name], val)
                                prev_written[name] = val
                            except Exception as write_err:
                                logger.error("[OPC .14 WRITE ERROR] Узел %-28s | %s", name, write_err)
                                # Убираем проблемный узел из списка записи до следующего переподключения
                                write_nodes.pop(name, None)
                                break

                    self.stop_event.wait(self.interval)

            except Exception as error:
                if not self.stop_event.is_set():
                    logger.error("[OPC .3] Ошибка: %s", error)
            finally:
                with self.lock:
                    self.conn_3 = False
                    self.buf_3_to_14.clear()
                try:
                    client.disconnect()
                except Exception:
                    pass

            if not self.stop_event.is_set():
                logger.warning("[OPC .3] Повторное подключение через %s сек", RECONNECT_DELAY)
                self.stop_event.wait(RECONNECT_DELAY)

    # --------------------------------------------------------
    # ПОТОК СЕРВЕРА 192.168.1.14 (читает r, пишет r/w)
    # --------------------------------------------------------
    def worker_14(self):
        prev_read = {}

        while not self.stop_event.is_set():
            client = Client(self.url_14)
            try:
                client.connect()
                logger.info("[OPC .14] Подключен: %s", self.url_14)

                read_nodes = {}
                write_nodes = {}
                write_types = {}

                for tag in self.tags_14_to_3:
                    node = client.get_node(tag["node_id_out"])
                    _ = node.get_data_type_as_variant_type()
                    read_nodes[tag["name"]] = node

                for tag in self.tags_3_to_14:
                    node = client.get_node(tag["node_id_out"])
                    vtype = node.get_data_type_as_variant_type()
                    if self._check_writable(node, tag["name"], "OPC .14"):
                        write_nodes[tag["name"]] = node
                        write_types[tag["name"]] = vtype

                with self.lock:
                    self.gen_14 += 1
                    current_gen = self.gen_14
                    self.buf_14_to_3.clear()
                    self.conn_14 = True

                prev_read.clear()
                prev_written = {}
                last_remote_gen = None

                while not self.stop_event.is_set():
                    # 1. Читаем теги 'r' для отправки на .3
                    current_values = {}
                    for name, node in read_nodes.items():
                        val = node.get_value()
                        current_values[name] = val

                    with self.lock:
                        self.buf_14_to_3 = {k: (v, current_gen) for k, v in current_values.items()}

                    for name, val in current_values.items():
                        if name not in prev_read:
                            logger.info("[OPC .14 READ ] INIT   | %-28s = %s", name, val)
                        elif prev_read[name] != val:
                            logger.info("[OPC .14 READ ] CHANGE | %-28s | %s -> %s", name, prev_read[name], val)
                        prev_read[name] = val

                    # 2. Пишем теги 'r/w', пришедшие с .3
                    with self.lock:
                        r_conn = self.conn_3
                        r_gen = self.gen_3
                        incoming = self.buf_3_to_14.copy()

                    if r_conn and incoming:
                        if r_gen != last_remote_gen:
                            prev_written.clear()
                            last_remote_gen = r_gen

                        for name, node in write_nodes.items():
                            if name not in incoming:
                                continue
                            raw_val, val_gen = incoming[name]
                            if val_gen != r_gen:
                                continue

                            val = cast_value(raw_val, write_types[name])
                            if name in prev_written and prev_written[name] == val:
                                continue
                            
                            try:
                                node.set_value(ua.DataValue(ua.Variant(val, write_types[name])))
                                if name not in prev_written:
                                    logger.info("[OPC .14 WRITE] INIT   | %-28s = %s", name, val)
                                else:
                                    logger.info("[OPC .14 WRITE] CHANGE | %-28s | %s -> %s", name, prev_written[name], val)
                                prev_written[name] = val
                            except Exception as write_err:
                                logger.error("[OPC .14 WRITE ERROR] Узел %-28s | %s", name, write_err)
                                # Убираем проблемный узел из списка записи до следующего переподключения
                                write_nodes.pop(name, None)
                                break
                    self.stop_event.wait(self.interval)

            except Exception as error:
                if not self.stop_event.is_set():
                    logger.error("[OPC .14] Ошибка: %s", error)
            finally:
                with self.lock:
                    self.conn_14 = False
                    self.buf_14_to_3.clear()
                try:
                    client.disconnect()
                except Exception:
                    pass

            if not self.stop_event.is_set():
                logger.warning("[OPC .14] Повторное подключение через %s сек", RECONNECT_DELAY)
                self.stop_event.wait(RECONNECT_DELAY)

    def start(self):
        if any(t.is_alive() for t in self.threads):
            return
        self.stop_event.clear()
        self.threads = [
            threading.Thread(target=self.worker_3, name="OPC_3", daemon=True),
            threading.Thread(target=self.worker_14, name="OPC_14", daemon=True),
        ]
        for t in self.threads:
            t.start()
        logger.info("Двусторонний OPC Mapper запущен")

    def stop(self):
        logger.info("Остановка OPC Mapper...")
        self.stop_event.set()
        for t in self.threads:
            t.join(timeout=10)
        logger.info("OPC Mapper остановлен")


def main():
    setup_logging()
    config = load_config()
    if config is None:
        return

    mapper = BidirectionalOPCMapper(config=config, url_3=OPC_3_URL, url_14=OPC_14_URL)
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

