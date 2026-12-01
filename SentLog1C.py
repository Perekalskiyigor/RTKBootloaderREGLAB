import requests
import json
import logging
import configparser
import datetime
from requests.auth import HTTPBasicAuth
import logging
import os
import shutil
from pathlib import Path
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)



logger1c = logging.getLogger("API1CLog")
logger1c.setLevel(logging.INFO)

# Чтобы при повторном import не добавлялись обработчики повторно
if not logger1c.handlers:
    file_handler = logging.FileHandler(
        "API1C.log",
        encoding="utf-8"
    )

    formatter = logging.Formatter(
        "%(asctime)s - %(levelname)s - %(message)s"
    )

    file_handler.setFormatter(formatter)
    logger1c.addHandler(file_handler)

# Не передаём сообщения в общий root logger
logger1c.propagate = False



config = configparser.ConfigParser()
config.read('config.ini', encoding='utf-8')

url_send_data = config['server']['url']
username = config['server']['username']
password = config['server']['password']
url_token = config['server']['url_token']
id_rtk = config['server']['id_rtk']
WHISKEY_LOG_DIR = config['server']['log_path']


def copy_log_to_whiskey(full_log_path):
    """
    Копирует лог на Whiskey с сохранением папки заказа.

    Возвращает сетевой путь при успехе,
    пустую строку при ошибке.
    """
    if not full_log_path:
        return ""

    try:
        source = Path(full_log_path)

        if not source.is_file():
            logger1c.error(
                "COPY LOG | File not found: %s", source
            )
            return ""

        # Имя папки заказа
        order_folder = source.parent.name

        # Папка заказа на Whiskey
        destination_dir = Path(WHISKEY_LOG_DIR) / order_folder
        destination_dir.mkdir(parents=True, exist_ok=True)

        # Полный путь назначения
        destination = destination_dir / source.name

        shutil.copy2(source, destination)

        logger1c.info(
            "COPY LOG SUCCESS | %s -> %s",
            source, destination
        )

        return str(destination)

    except (OSError, shutil.Error) as e:
        logger1c.error(
            "COPY LOG FAILED | path=%s | error=%s",
            full_log_path, e
        )
        return ""


def get_token():
    logger1c.info("Receive new token")
    data = {
        'grant_type': 'CLIENT_CREDENTIALS'
    }

    headers = {
        'Content-Type': 'application/x-www-form-urlencoded'
    }

    try:
        response = requests.post(
            url_token,
            data=data,
            headers=headers,
            auth=(username, password),
            verify=False,
            timeout=10
        )

        print("TOKEN STATUS:", response.status_code)
        print("TOKEN RESPONSE:", response.text)

        if response.status_code == 200:
            token_data = response.json()
            token = token_data.get('id_token') or token_data.get('access_token')
            logging.info("API1C - Receive new token")
            return token
        else:
            logging.error(
                f"API1C - Token request failed with status {response.status_code}: {response.text}"
            )
            logger1c.error(
                "Token request failed | HTTP=%s | response=%s",
                response.status_code,
                response.text
            )
            return None

    except Exception as e:
        logger1c.exception(
        "Error receiving token | error=%s",
        str(e)
        )
        return None


# ====================== УСПЕШНАЯ ПРОШИВКА ======================
def send_success_log(board_dict):
    """
    Формируем JSON вида:

    {
      "rtk_id": "...",
      "order": "...",
      "version": "...",
      "good": [{
        "board": {
          "number": "Z00390116",
          "tray_number": "123455"
        },
        "operator": "A.Eliseeva",
        "error": 0,
        "dm_code_time": "...",
        "firmware_finished_time": "...",
        "board_output_time": "..."
      }],
      "bad": []
    }
    """

    token = get_token()
    if not token:
        logging.error("Не удалось получить токен")
        print("Не удалось получить токен")
        return None

    now = datetime.datetime.now().isoformat()

    good_item = board_dict["good"][0]

    # Берём таймстемпы из словаря, если есть, иначе ставим now
    ts = good_item.get("timestamps", {})
    dm_code_time = ts.get("dm_code_time", now)
    firmware_finished_time = ts.get("firmware_finished_time", now)
    board_output_time = ts.get("board_output_time", now)

    payload = {
            "rtk_id": id_rtk,
            "order": board_dict["order"],
            "version": board_dict["version"],
            "message_type": board_dict.get("message_type"),

            "product_name": board_dict.get("product_name"),
            "product": board_dict.get("product"),

            "marking_templates": board_dict["marking_templates"],

            "good": [
                {
                    "module": {
                        "number": good_item["module"]["number"],
                        "number8": good_item["module"]["number8"],
                        "number15": good_item["module"]["number15"]
                    },
                    "board": {
                        "number": good_item["board"]["number"]
                    },
                    "operator": good_item["operator"],
                    "error": good_item.get("error", 0),
                    "timestamps": ts,
                    "full_log_path": "",
                    "dm_code_time": dm_code_time,
                    "firmware_finished_time": firmware_finished_time,
                    "board_output_time": board_output_time
                }
            ],
            "bad": []
        }

    print("== JSON Request Body (SUCCESS) ==")
    print(json.dumps(payload, indent=2, ensure_ascii=False))

    logger1c.info(
    "SEND BOARD_GOOD | payload=%s",
    json.dumps(payload, ensure_ascii=False)
    )

    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {token}',
    }

    try:
        response = requests.post(
            url_send_data,
            json=payload,
            headers=headers,
            verify=False,
            timeout=10
        )

        logger1c.info(
                    "RESPONSE BOARD_GOOD | HTTP=%s | response=%s",
                    response.status_code,
                    response.text
                )
        
        response.raise_for_status()

        
        print(f"\nУспешно отправлено: {response.status_code}")

        try:
            return response.json()
        except ValueError:
            logging.warning("Response is not JSON or empty")
            return response.text

    except requests.exceptions.RequestException as e:
        logger1c.exception(
        "REQUEST ERROR | error=%s",
        str(e)
        )
        print(f"\nОшибка отправки: {e}")
        return None


# ====================== НЕУСПЕШНАЯ ПРОШИВКА ======================
def send_unsuccess_log(board_dict):
    """
    Формируем JSON вида:

    {
      "rtk_id": "...",
      "order": "...",
      "version": "...",
      "good": [],
      "bad": [{
        "board": {"number": "Z01137499"},
        "error": 6,
        "operator": "A.Eliseeva",
        "dm_code_time": "...",
        "firmware_finished_time": "...",
        "board_output_time": "..."
      }]
    }
    """

    now = datetime.datetime.now().isoformat()

    bad_item = board_dict["bad"][0]

    ts = bad_item.get("timestamps", {})
    dm_code_time = ts.get("dm_code_time", now)
    firmware_finished_time = ts.get("firmware_finished_time", now)
    board_output_time = ts.get("board_output_time", now)
    network_log_path = copy_log_to_whiskey(
    bad_item.get("full_log_path", "")
    )

    payload = {
            "rtk_id": id_rtk,
            "order": board_dict["order"],
            "version": board_dict["version"],
            "message_type": board_dict.get("message_type"),

            "product_name": board_dict.get("product_name"),
            "product": board_dict.get("product"),

            "marking_templates": board_dict["marking_templates"],

            "good": [],
            "bad": [
                {
                    "board": {
                        "number": bad_item["board"]["number"]
                    },
                    "operator": bad_item["operator"],
                    "error": bad_item["error"],
                    "timestamps": ts,
                    "full_log_path": network_log_path,
                    "dm_code_time": dm_code_time,
                    "firmware_finished_time": firmware_finished_time,
                    "board_output_time": board_output_time
                }
            ]
        }
    
    print("== JSON Request Body (UNSUCCESS) ==")
    print(json.dumps(payload, indent=2, ensure_ascii=False))

    logger1c.info(
    "SEND BOARD_BAD | payload=%s",
    json.dumps(payload, ensure_ascii=False)
    )

    # Лучше тоже через токен, чтобы было одинаково,
    # но если сервер ждёт BasicAuth — можно вернуть как у тебя было.
    token = get_token()
    if not token:
        logging.error("Не удалось получить токен")
        print("Не удалось получить токен")
        return None

    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {token}',
    }

    try:
        response = requests.post(
            url_send_data,
            json=payload,
            headers=headers,
            verify=False,
            timeout=10
        )

        logger1c.info(
                    "RESPONSE BOARD_BAD | HTTP=%s | response=%s",
                    response.status_code,
                    response.text
                )
        
        response.raise_for_status()

        
        print(f"\nУспешно отправлено: {response.status_code}")

        try:
            return response.json()
        except ValueError:
            logging.warning("Response is not JSON or empty")
            return response.text

    except requests.exceptions.RequestException as e:
        logger1c.exception(
        "REQUEST ERROR | error=%s",
        str(e)
        )
        print(f"\nОшибка отправки: {e}")
        return None



now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")

components = {
    "3.183.032": "Защелка V2 на din-рейку корпуса модуля IO R050",
    "3.220.168": "Коробка из картона для модуля ввода/вывода R050",
    "3.183.034": "Левая половина V2 корпуса модуля IO R050",
    "2.180.609": "Световод V2 корпуса модуля IO R050 в сборе",
    "2.180.608": "Правая половина V2 корпуса модуля IO R050 в сборе",
    "2.180.548": "Клеммная колодка R050 18 контактов (Terminal block R050 18-pin)",
    "2.143.266": "Плата PLC050_DO16_012_V1A_УЭД"
}

marking_templates = [
    {
        "type": "left",
        "type_RU": "Левая боковая сторона",
        "path": r"\\Whiskey-service\erp\20261125\R050 IO (ABA_РТК)_типовой файл маркировки_LEFT.le"
    },
    {
        "type": "front",
        "type_RU": "Передняя сторона",
        "path": r"\\Whiskey-service\erp\20261125\R050 IO (ABA_РТК)_типовой файл маркировки_FRONT.le"
    }
]

board_dict_success = {
    "rtk_id": "RTK_R050_BoardsIO_2",
    "order": "ЗНП-58933.1.1",
    "version": "1.0.15.6",
    "message_type": "firmware_log",

    "product_name": "Модуль дискретного вывода 24 В DC, 0,5 А, 16 каналов, общая Г/И",
    "product": "R050 DO 16 012-000-ABA",

    "marking_templates": marking_templates,

    "good": [
        {
            "module": {
                "number": "V01559162",
                "number8": "26064686",
                "number15": "089391126064686"
            },
            "board": {
                "number": "Z01795726T"
            },
            "operator": "i.perekalskii",
            "error": 0,
            "timestamps": {
                "dm_code_time": now,
                "firmware_finished_time": now,
                "board_output_time": now
            }
        },
        {
            "module": {
                "number": "V01559163",
                "number8": "26064687",
                "number15": "089391126064687"
            },
            "board": {
                "number": "Z01795732T"
            },
            "operator": "i.perekalskii",
            "error": 0,
            "timestamps": {
                "dm_code_time": now,
                "firmware_finished_time": now,
                "board_output_time": now
            }
        },
        {
            "module": {
                "number": "V01559161",
                "number8": "26064688",
                "number15": "089391126064688"
            },
            "board": {
                "number": "Z01795780T"
            },
            "operator": "i.perekalskii",
            "error": 0,
            "timestamps": {
                "dm_code_time": now,
                "firmware_finished_time": now,
                "board_output_time": now
            }
        }
    ],

    "bad": []
}

# Вызов
# response = send_success_log(board_dict_success)
# print("Ответ сервера:", response)

board_dict_fail = {
    "rtk_id": "RTK_R050_BoardsIO_2",
    "order": "ЗНП-58933.1.1",
    "version": "1.0.15.6",
    "message_type": "firmware_log",

    "product_name": "Модуль дискретного вывода 24 В DC, 0,5 А, 16 каналов, общая Г/И",
    "product": "R050 DO 16 012-000-ABA",

    "marking_templates": marking_templates,

    "good": [],

    "bad": [
        {
            "module": {
                "number": "V01559161",
                "number8": "26064688",
                "number15": "089391126064688"
            },
            "board": {
                "number": "Z01795780T"
            },
            "operator": "i.perekalskii",
            "error": 2,
            "timestamps": {
                "dm_code_time": now,
                "firmware_finished_time": now,
                "board_output_time": now
            }
        }
    ]
}




if __name__ == "__main__":
    
    # response = send_success_log(board_dict_fail)
    # print("Ответ сервера:", response)

    # response = send_unsuccess_log(board_dict_fail)
    # print("Ответ сервера:", response)

    # Вызов
    response = send_unsuccess_log(board_dict_fail)
    #response = send_success_log(board_dict_success)
    print("Ответ сервера:", response)


#     source_path = board_dict_fail["bad"][0]["full_log_path"]

#     print("Исходный файл:", source_path)

#     result = copy_log_to_whiskey(source_path)

#     if result:
#         print("КОПИРОВАНИЕ УСПЕШНО")
#         print("Сетевой путь:", result)
#         print("Файл существует:", Path(result).is_file())
#     else:
#         print("ОШИБКА КОПИРОВАНИЯ")
#         print("Смотри API1C.log")



# response = send_unsuccess_log(board_dict_fail)

# print("\nОТВЕТ 1С:")
# print(response)
