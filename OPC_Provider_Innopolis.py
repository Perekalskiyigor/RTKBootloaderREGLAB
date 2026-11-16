
import json
import logging
from pathlib import Path
import logging
import threading
from opcua import Client, ua
import time



logger = logging.getLogger("RTKProviderInnopolis")



import logging
import threading
from opcua import Client, ua

logger = logging.getLogger("RTKProviderInnopolis")


class OPCMapper:
    """Маппинг OPC UA тегов между двумя серверами."""

    def __init__(self, config, url_in, url_out):
        self.config = config
        self.tags = config["tags"]

        self.url_in = url_in
        self.url_out = url_out

        self.interval = (
            config["provider"]["poll_interval_ms"] / 1000.0
        )

        # Общие переменные
        self.shared_values = {}
        self.lock = threading.Lock()

        # Управление потоками
        self.stop_event = threading.Event()
        self.threads = []

        # Типы данных из конфигурации
        self.types = {
            "INT": ua.VariantType.Int16,
            "Int16": ua.VariantType.Int16,
            "Int32": ua.VariantType.Int32,
            "UInt16": ua.VariantType.UInt16,
            "UInt32": ua.VariantType.UInt32,
            "BOOL": ua.VariantType.Boolean,
            "REAL": ua.VariantType.Float,
            "FLOAT": ua.VariantType.Float
        }

    def read_incoming(self):
        """Поток №1: чтение входящих OPC UA тегов."""

        while not self.stop_event.is_set():
            client = Client(self.url_in)

            try:
                client.connect()
                logger.info("OPC IN подключен: %s", self.url_in)

                # Прогрев: получаем объекты узлов
                nodes = {}

                for tag in self.tags:
                    name = tag["name"]
                    node = client.get_node(tag["node_id_in"])

                    # Проверяем доступность и тип
                    node.get_data_type_as_variant_type()

                    nodes[name] = node

                logger.info(
                    "OPC IN: прогрето %s узлов", len(nodes)
                )

                while not self.stop_event.is_set():
                    for name, node in nodes.items():
                        try:
                            value = node.get_value()

                            # Блокируем только общий буфер
                            with self.lock:
                                self.shared_values[name] = value

                        except Exception as error:
                            logger.error(
                                "Ошибка чтения %s: %s",
                                name, error
                            )
                            raise

                    self.stop_event.wait(self.interval)

            except Exception as error:
                logger.error("OPC IN: %s", error)
                self.stop_event.wait(3)

            finally:
                try:
                    client.disconnect()
                except Exception:
                    pass

    def write_outgoing(self):
        """Поток №2: запись значений в исходящие OPC UA теги."""

        while not self.stop_event.is_set():
            client = Client(self.url_out)

            try:
                client.connect()
                logger.info("OPC OUT подключен: %s", self.url_out)

                # Прогрев исходящих узлов
                nodes = {}

                for tag in self.tags:
                    name = tag["name"]
                    node = client.get_node(tag["node_id_out"])

                    # Проверяем, что узел существует
                    node.get_data_type_as_variant_type()

                    nodes[name] = node

                logger.info(
                    "OPC OUT: прогрето %s узлов", len(nodes)
                )

                while not self.stop_event.is_set():

                    # Снимок общего буфера
                    with self.lock:
                        values = self.shared_values.copy()

                    for tag in self.tags:
                        name = tag["name"]

                        # Ещё не получили значение
                        if name not in values:
                            continue

                        try:
                            value = values[name]

                            # Тип данных из JSON
                            type_name = tag["type"]
                            variant_type = self.types[type_name]

                            # Преобразование значения
                            if variant_type == ua.VariantType.Boolean:
                                value = bool(value)
                            elif variant_type == ua.VariantType.Float:
                                value = float(value)
                            else:
                                value = int(value)

                            # Формируем OPC UA значение
                            variant = ua.Variant(
                                value,
                                variant_type
                            )

                            data_value = ua.DataValue(variant)

                            # Запись в исходящий узел
                            nodes[name].set_value(data_value)

                        except (ValueError, TypeError, KeyError, OverflowError) as error:
                            logger.error(
                                "Ошибка данных %s: %s",
                                name, error
                            )
                        except Exception as error:
                            logger.error(
                                "Ошибка записи %s: %s",
                                name, error
                            )
                            raise

                    self.stop_event.wait(self.interval)

            except Exception as error:
                logger.error("OPC OUT: %s", error)
                self.stop_event.wait(3)

            finally:
                try:
                    client.disconnect()
                except Exception:
                    pass

    def start(self):
        """Запуск двух потоков."""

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

    def stop(self):
        """Остановка потоков."""

        self.stop_event.set()

        for thread in self.threads:
            thread.join()

        logger.info("OPC Mapper остановлен")




def load_config(config_path="confiINOPOLIS.json"):
    """Загрузка конфигурации RTK Provider."""

    path = Path(config_path)

    if not path.is_file():
        logger.error("Ошибка: файл конфигурации не найден: %s", path)
        return None

    try:
        with path.open("r", encoding="utf-8") as file:
            config = json.load(file)

        if not isinstance(config, dict):
            raise ValueError("Конфигурация должна быть JSON-объектом")

        if not isinstance(config.get("tags"), list):
            raise ValueError("В конфигурации отсутствует массив tags")

        logger.info("ОК: файл конфигурации найден и загружен")
        return config

    except (OSError, ValueError) as error:
        logger.error("Ошибка: конфигурация не загружена: %s", error)
        return None


def print_tags(config):
    """Вывод списка пар OPC UA тегов из конфигурации."""

    tags = config.get("tags", [])

    print(f"\nЗагружено пар тегов: {len(tags)}")
    print("=" * 70)

    for tag in tags:
        print(f"Name:        {tag['name']}")
        print(f"Node ID IN:  {tag['node_id_in']}")
        print(f"Node ID OUT: {tag['node_id_out']}")
        print(f"Type:        {tag['type']}")
        print("-" * 70)


# Запуск
if __name__ == "__main__":

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s"
    )

    config = load_config()

    if config is not None:
        print_tags(config)

        mapper = OPCMapper(
            config=config,
            url_in="opc.tcp://192.168.1.3:48010",
            url_out="opc.tcp://127.0.0.1:4840"
        )

        try:
            mapper.start()

            while True:
                time.sleep(1)

        except KeyboardInterrupt:
            mapper.stop()
