
import json
import time
import logging

from opcua import Server, ua

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logger = logging.getLogger("InnopolisEmulator")

CONFIG_FILE = "confiINOPOLIS.json"
ENDPOINT = "opc.tcp://127.0.0.1:4840"


def main():
    with open(CONFIG_FILE, "r", encoding="utf-8") as file:
        config = json.load(file)

    server = Server()
    server.set_endpoint(ENDPOINT)
    server.set_server_name("Innopolis OPC UA Emulator")

    # В тестовом сервере используем namespace 2,
    # как в текущем конфиге.
    ns = server.register_namespace(
        "urn:innopolis:opcua:emulator"
    )

    objects = server.get_objects_node()
    root = objects.add_object(ns, "InnopolisTags")

    variables = {}

    for tag in config["tags"]:
        name = tag["name"]
        node_id = ua.NodeId.from_string(
            tag["node_id_out"]
        )

        # В исходном списке Иннополиса тип UInt16
        variable = root.add_variable(
            node_id,
            name,
            ua.Variant(0, ua.VariantType.UInt16)
        )

        # Для тестирования разрешаем запись всех тегов
        variable.set_writable()

        variables[name] = variable

        logger.info(
            "Создан тег: %s | %s",
            name,
            node_id
        )

    server.start()

    logger.info("Эмулятор запущен: %s", ENDPOINT)
    logger.info("Создано тегов: %s", len(variables))

    previous_values = {}

    try:
        while True:
            for name, variable in variables.items():
                value = variable.get_value()

                if previous_values.get(name) != value:
                    logger.info(
                        "Тег %-28s = %s",
                        name,
                        value
                    )
                    previous_values[name] = value

            time.sleep(0.5)

    except KeyboardInterrupt:
        logger.info("Останавливаем эмулятор")

    finally:
        server.stop()


if __name__ == "__main__":
    main()
