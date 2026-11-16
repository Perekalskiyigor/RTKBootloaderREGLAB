
import json
import time
import logging

from opcua import Server, ua


# ============================================================
# НАСТРОЙКИ
# ============================================================

CONFIG_FILE = "confiINOPOLIS.json"
ENDPOINT = "opc.tcp://127.0.0.1:4840"

POLL_INTERVAL = 0.5

# ============================================================
# НАЧАЛЬНЫЕ ЗНАЧЕНИЯ СИГНАЛОВ ИННОПОЛИСА
# ============================================================
# 0   - нет сигнала
# 1   - активен / есть плата
# 100 - команда / запрос / положение
# 200 - операция завершена (для статусов кареток)
#
# Значения устанавливаются при запуске эмулятора.
# Меняй их здесь для тестирования.
# ============================================================

INITIAL_VALUES = {
    "OPC_Server_Error_Code": 0,
    "OPC_Server_Status": 1,

    # Life Bit
    "OPC_From_PLC": 1,
    "OPC_From_Robot": 0,

    # Обмен платами
    "OPC_Request": 0,
    "OPC_Response": 0,

    # Каретка 1
    "OPC_Place1": 1,
    "OPC_Place2": 1,
    "OPC_Place3": 0,
    "OPC_Place4": 0,
    "OPC_Carriage1_Position": 0,
    "OPC_Carriage1_Status": 0,

    # Каретка 2
    "OPC_Place5": 0,
    "OPC_Place6": 0,
    "OPC_Place7": 0,
    "OPC_Place8": 0,
    "OPC_Carriage2_Position": 0,
    "OPC_Carriage2_Status": 0,
}


# ============================================================
# ЛОГИРОВАНИЕ
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logging.getLogger("opcua").setLevel(logging.WARNING)

logger = logging.getLogger("InnopolisEmulator")


# ============================================================
# ЗАПУСК ЭМУЛЯТОРА
# ============================================================

def main():

    with open(CONFIG_FILE, "r", encoding="utf-8") as file:
        config = json.load(file)

    server = Server()
    server.set_endpoint(ENDPOINT)
    server.set_server_name("Innopolis OPC UA Emulator")

    ns = server.register_namespace(
        "urn:innopolis:opcua:emulator"
    )

    if ns != 2:
        raise RuntimeError(
            f"Ожидался namespace 2, получен {ns}"
        )

    objects = server.get_objects_node()

    root = objects.add_object(
        ns,
        "InnopolisTags"
    )

    variables = {}

    # --------------------------------------------------------
    # СОЗДАНИЕ OPC UA ТЕГОВ
    # --------------------------------------------------------

    for tag in config["tags"]:

        name = tag["name"]
        node_id = ua.NodeId.from_string(
            tag["node_id_out"]
        )

        value = INITIAL_VALUES.get(name, 0)

        if not isinstance(value, int) or not 0 <= value <= 65535:
            raise ValueError(
                f"Недопустимое значение {name}: {value}"
            )

        variable = root.add_variable(
            node_id,
            name,
            ua.Variant(
                value,
                ua.VariantType.UInt16
            )
        )

        # Разрешаем запись через OPC UA клиент
        variable.set_writable()

        variables[name] = variable

        logger.info(
            "INIT | %-28s = %s",
            name,
            value
        )

    # --------------------------------------------------------
    # ЗАПУСК СЕРВЕРА
    # --------------------------------------------------------

    server.start()

    logger.info("=" * 60)
    logger.info("ИМИТАТОР ИННОПОЛИСА ЗАПУЩЕН")
    logger.info("Endpoint: %s", ENDPOINT)
    logger.info("Создано тегов: %s", len(variables))
    logger.info("=" * 60)

    previous_values = {
        name: variable.get_value()
        for name, variable in variables.items()
    }

    try:
        while True:

            for name, variable in variables.items():

                try:
                    value = variable.get_value()

                    if previous_values[name] != value:

                        logger.info(
                            "CHANGE | %-28s | %s -> %s",
                            name,
                            previous_values[name],
                            value
                        )

                        previous_values[name] = value

                except Exception as error:
                    logger.error(
                        "Ошибка чтения %s: %s",
                        name,
                        error
                    )

            time.sleep(POLL_INTERVAL)

    except KeyboardInterrupt:
        logger.info("Остановка эмулятора")

    finally:
        server.stop()
        logger.info("Эмулятор остановлен")


if __name__ == "__main__":
    main()
