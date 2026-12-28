# == monitor.py Author: Zuinige Rijder ==============================
"""
Patched version: writes CSV AND inserts into SQLite database IONIQ5.db
"""

from os import path
import re
import subprocess
import sys
import io
import configparser
import traceback
import logging
import logging.config
import requests
from pathlib import Path
from datetime import datetime, timedelta
import typing
import sqlite3
from dateutil.relativedelta import relativedelta
from hyundai_kia_connect_api import VehicleManager, Vehicle, exceptions
from hyundai_kia_connect_api.Token import Token
import json
import os
from monitor_utils import (
    arg_has,
    dbg,
    float_to_string_no_trailing_zero,
    get,
    get_bool,
    get_filepath,
    get_last_line,
    get_safe_bool,
    get_safe_datetime,
    get_safe_float,
    km_to_mile,
    same_day,
    set_dbg,
    set_vin,
    sleep_a_minute,
    sleep_seconds,
    to_int,
)

from mqtt_utils import (
    send_dailystats_csv_line_to_mqtt,
    send_monitor_csv_line_to_mqtt,
    send_tripinfo_csv_line_to_mqtt,
    stop_mqtt,
)
from domoticz_utils import (
    send_dailystats_csv_line_to_domoticz,
    send_monitor_csv_line_to_domoticz,
    send_tripinfo_csv_line_to_domoticz,
)

# ---------------- SQLite Setup ----------------
DB_FILE = "/home/pi/ftp/IONIQ5.db"

def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS monitor (
        datetime TEXT,
        longitude REAL,
        latitude REAL,
        engineOn INTEGER,
        battery12V REAL,
        odometer REAL,
        soc REAL,
        charging INTEGER,
        plugged INTEGER,
        address TEXT,
        ev_range INTEGER
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS dailystats (
        date TEXT,
        distance REAL,
        distance_unit TEXT,
        total_consumed REAL,
        regenerated_energy REAL,
        engine_consumption REAL,
        climate_consumption REAL,
        onboard_electronics_consumption REAL,
        battery_care_consumption REAL
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS tripinfo (
        date TEXT,
        start_time TEXT,
        drive_time TEXT,
        idle_time TEXT,
        distance REAL,
        avg_speed REAL,
        max_speed REAL
    )
    """)

    conn.commit()
    return conn

DB_CONN = init_db()
# ------------------------------------------------

SCRIPT_DIRNAME = path.abspath(path.dirname(__file__))
logging.config.fileConfig(f"{SCRIPT_DIRNAME}/logging_config.ini")
D = arg_has("debug")
if D:
    set_dbg()

# keep forceupdate and cacheupdate as keyword, but do nothing with them
KEYWORD_LIST = ["forceupdate", "cacheupdate", "debug", "test"]
KEYWORD_ERROR = False
for kindex in range(1, len(sys.argv)):
    if sys.argv[kindex].lower() not in KEYWORD_LIST:
        print("Unknown keyword: " + sys.argv[kindex])
        KEYWORD_ERROR = True

if KEYWORD_ERROR or arg_has("help"):
    print("Usage: python monitor.py")
    sys.exit(-1)

TEST = arg_has("test")

# == read monitor in monitor.cfg ===========================
parser = configparser.ConfigParser()
parser.read(get_filepath("monitor.cfg"))
monitor_settings = dict(parser.items("monitor", raw=True))

REGION = monitor_settings["region"]
# Energiecontroller: OneApp/CCI-inlog (regio 9) via BLUELINK_REGION; de oude
# EU-inlog (regio 1) wordt door Hyundai geblokkeerd.
REGION = os.environ.get("BLUELINK_REGION", REGION)
# Gedeelde inlog met energy_controller/tools/bluelink_cli.py: niet elk uur
# opnieuw met het wachtwoord inloggen (Hyundai ziet dat als misbruik).
SHARED_TOKEN_FILE = os.environ.get("BLUELINK_TOKEN_FILE", "/home/pi/.config/bluelink/token.json")


def load_shared_token():
    try:
        with open(SHARED_TOKEN_FILE, encoding="utf-8") as f:
            return Token.from_dict(json.load(f))
    except (OSError, ValueError, TypeError, KeyError):
        return None


def save_shared_token(token):
    if token is None:
        return
    try:
        os.makedirs(os.path.dirname(SHARED_TOKEN_FILE), mode=0o700, exist_ok=True)
        tmp = SHARED_TOKEN_FILE + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(token.to_dict(), f)
        os.replace(tmp, SHARED_TOKEN_FILE)
    except OSError as ex:
        logging.warning(f"Token niet opgeslagen: {ex}")
BRAND = monitor_settings["brand"]
USERNAME = monitor_settings["username"]
PASSWORD = monitor_settings["password"]
PIN = monitor_settings["pin"]
USE_GEOCODE = get_bool(monitor_settings, "use_geocode", False)
USE_GEOCODE_EMAIL = get_bool(monitor_settings, "use_geocode_email", False)
GEOCODE_PROVIDER = to_int(get(monitor_settings, "geocode_provider", "1"))
if GEOCODE_PROVIDER < 1 or GEOCODE_PROVIDER > 2:
    logging.error("Invalid GEOCODE_PROVIDER in monitor.cfg, expected 1 or 2")
    sys.exit(-1)

GOOGLE_API_KEY = get(monitor_settings, "google_api_key", "")
if len(GOOGLE_API_KEY) == 0:
    GOOGLE_API_KEY = None

if GEOCODE_PROVIDER == 2 and GOOGLE_API_KEY is None:
    logging.error("Missing GOOGLE_API_KEY in monitor.cfg")
    sys.exit(-1)

LANGUAGE = monitor_settings["language"]
ODO_METRIC = get(monitor_settings, "odometer_metric", "km").lower()
MONITOR_INFINITE = get_bool(monitor_settings, "monitor_infinite", False)
MONITOR_INFINITE_INTERVAL_MINUTES = to_int(get(monitor_settings, "monitor_infinite_interval_minutes", "60"))
MONITOR_EXECUTE_COMMANDS_WHEN_SOMETHING_WRITTEN_OR_ERROR = get(monitor_settings, "monitor_execute_commands_when_something_written_or_error", "")
MONITOR_FORCE_SYNC_WHEN_ODOMETER_DIFFERENT_LOCATION_WORKAROUND = get_bool(monitor_settings, "monitor_force_sync_when_odometer_different_location_workaround", False)
MONITOR_FORCE_SYNC_MAX_COUNT = to_int(get(monitor_settings, "monitor_force_sync_max_count", "10"))
MONITOR_FORCE_SYNC_COUNT = 0
MONITOR_SOMETHING_WRITTEN_OR_ERROR = False

# ---------------- Helper functions ----------------
def to_miles_needed(vehicle: Vehicle) -> bool:
    """Return True if odometer needs conversion from km to miles"""
    return ODO_METRIC == "mi" and vehicle.odometer_unit == "km"

# ---------------- Patched writeln ----------------
def writeln(filename: str, string: str) -> None:
    """append line at monitor text file and insert into SQLite"""
    global MONITOR_SOMETHING_WRITTEN_OR_ERROR
    _ = D and dbg(string)
    monitor_csv_file = Path(filename)
    write_header = False
    if not monitor_csv_file.is_file():
        monitor_csv_file.touch()
        write_header = True
    with monitor_csv_file.open("a", encoding="utf-8") as file:
        if write_header:
            file.write("datetime, longitude, latitude, engineOn, 12V%, odometer, SOC%, charging, plugged, address, EV range\n")
        file.write(string + "\n")
        MONITOR_SOMETHING_WRITTEN_OR_ERROR = True

    # --- NEW: insert into SQLite ---
    values = [v.strip() for v in string.split(",")]
    cursor = DB_CONN.cursor()
    cursor.execute("INSERT INTO monitor VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
    DB_CONN.commit()


# ---------------- Patched handle_daily_stats ----------------
def handle_daily_stats(vehicle: Vehicle, number_of_vehicles: int) -> None:
    global MONITOR_SOMETHING_WRITTEN_OR_ERROR
    daily_stats = vehicle.daily_stats
    if daily_stats is None or len(daily_stats) == 0:
        return

    filename = "monitor.dailystats.csv"
    if number_of_vehicles > 1:
        filename = "monitor.dailystats." + vehicle.VIN + ".csv"
    dailystats_file = Path(filename)
    write_header = False
    if not dailystats_file.is_file():
        dailystats_file.touch()
        write_header = True
    with dailystats_file.open("a", encoding="utf-8") as file:
        if write_header:
            file.write("date, distance, distance_unit, total_consumed, regenerated_energy, engine_consumption, climate_consumption, onboard_electronics_consumption, battery_care_consumption\n")

        today_time_str = datetime.now().strftime("%H:%M")
        last_line = get_last_line(Path(filename))
        last_date = last_line.split(",")[0].strip()

        i = len(daily_stats)
        while i > 0:
            i -= 1
            stat = daily_stats[i]
            dailystats_date = stat.date.strftime("%Y%m%d")
            distance = float(stat.distance)
            distance_unit = vehicle.odometer_unit
            if to_miles_needed(vehicle):
                distance = km_to_mile(distance)
                distance_unit = ODO_METRIC
            line = f"{float_to_string_no_trailing_zero(distance)}, {distance_unit}, {stat.total_consumed}, {stat.regenerated_energy}, {stat.engine_consumption}, {stat.climate_consumption}, {stat.onboard_electronics_consumption}, {stat.battery_care_consumption}"
            if dailystats_date >= last_date:
                full_line = f"{dailystats_date} {today_time_str}, {line}"
                file.write(full_line + "\n")
                send_dailystats_csv_line_to_mqtt(full_line)
                send_dailystats_csv_line_to_domoticz(full_line)
                MONITOR_SOMETHING_WRITTEN_OR_ERROR = True

                # --- NEW: insert into SQLite ---
                values = [v.strip() for v in full_line.split(",")]
                cursor = DB_CONN.cursor()
                cursor.execute("INSERT INTO dailystats VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
                DB_CONN.commit()


# ---------------- Patched handle_day_trip_info ----------------
def handle_day_trip_info(manager: VehicleManager, vehicle: Vehicle, file: io.TextIOWrapper,
                         month_trip_info, last_date: str, last_hhmmss: str, last_line: str) -> tuple[str, str]:
    global MONITOR_SOMETHING_WRITTEN_OR_ERROR
    for day in month_trip_info.day_list:
        yyyymmdd = day.yyyymmdd
        if yyyymmdd >= last_date:
            manager.update_day_trip_info(vehicle.id, yyyymmdd)
            day_trip_info = vehicle.day_trip_info
            if day_trip_info is not None:
                for trip in reversed(day_trip_info.trip_list):
                    hhmmss = trip.hhmmss
                    if yyyymmdd > last_date or hhmmss > last_hhmmss:
                        distance = float(trip.distance)
                        avg_speed = float(trip.avg_speed)
                        max_speed = float(trip.max_speed)
                        if to_miles_needed(vehicle):
                            distance = km_to_mile(distance)
                            avg_speed = km_to_mile(avg_speed)
                            max_speed = km_to_mile(max_speed)
                        line = f"{yyyymmdd},{hhmmss},{trip.drive_time},{trip.idle_time},{float_to_string_no_trailing_zero(distance)},{avg_speed:.0f},{max_speed:.0f}"
                        file.write(line + "\n")
                        send_tripinfo_csv_line_to_mqtt(line)
                        send_tripinfo_csv_line_to_domoticz(line)
                        MONITOR_SOMETHING_WRITTEN_OR_ERROR = True

                        # --- NEW: insert into SQLite ---
                        values = [v.strip() for v in line.split(",")]
                        cursor = DB_CONN.cursor()
                        cursor.execute("INSERT INTO tripinfo VALUES (?, ?, ?, ?, ?, ?, ?)", values)
                        DB_CONN.commit()

                        last_date = yyyymmdd
                        last_hhmmss = hhmmss
    return last_date, last_hhmmss

# ---------------- handle_trip_info ----------------
def handle_trip_info(manager: VehicleManager, vehicle: Vehicle, number_of_vehicles: int) -> None:
    """Handle trip info"""
    now = datetime.now()
    filename = "monitor.tripinfo.csv"
    if number_of_vehicles > 1:
        filename = "monitor.tripinfo." + vehicle.VIN + ".csv"
    write_header = False
    monitor_tripinfo_csv_file = Path(filename)
    if not monitor_tripinfo_csv_file.is_file():
        monitor_tripinfo_csv_file.touch()
        write_header = True
    last_line = get_last_line(Path(filename))
    last_date = last_line.split(",")[0].strip().split(" ")[0].strip()
    last_line_splitted = last_line.split(",")
    last_hhmmss = "000000"
    if len(last_line_splitted) > 6 and "Date," not in last_line:
        last_hhmmss = last_line_splitted[1]
    with monitor_tripinfo_csv_file.open("a", encoding="utf-8") as file:
        from_month = now
        if write_header:
            file.write("Date, Start time, Drive time, Idle time, Distance, Avg speed, Max speed\n")
            from_month = now - relativedelta(months=3)
        else:
            if now.day == 1:
                from_month = now - relativedelta(months=1)

        while from_month <= now:
            yyyymm = from_month.strftime("%Y%m")
            from_month = from_month + relativedelta(months=1)
            manager.update_month_trip_info(vehicle.id, yyyymm)
            month_trip_info = vehicle.month_trip_info
            if month_trip_info is not None:
                last_date, last_hhmmss = handle_day_trip_info(
                    manager,
                    vehicle,
                    file,
                    month_trip_info,
                    last_date,
                    last_hhmmss,
                    last_line,
                )


# ---------------- get_odometer_str ----------------
def get_odometer_str(vehicle: Vehicle) -> str:
    """get odometer string"""
    odometer = vehicle.odometer
    if odometer is None:
        odometer = 0.0
    if to_miles_needed(vehicle):
        odometer = km_to_mile(odometer)
    odometer_str = f"{float_to_string_no_trailing_zero(odometer)}"
    return odometer_str


# ---------------- handle_one_vehicle ----------------
def handle_one_vehicle(manager: VehicleManager, vehicle_id: str, number_of_vehicles: int) -> bool:
    """handle one vehicle and return if error occurred"""
    global MONITOR_FORCE_SYNC_COUNT
    vehicle: Vehicle = MANAGER.vehicles[vehicle_id]
    try:
        handle_trip_info(manager, vehicle, number_of_vehicles)
    except Exception as ex:
        logging.warning("Warning: handle_trip_info Exception: " + str(ex))
        traceback.print_exc()

    filename = "monitor.csv"
    if number_of_vehicles > 1:
        filename = "monitor." + vehicle.VIN + ".csv"
    prev_line = get_last_line(Path(filename)).strip()
    list_prev_line = prev_line.split(",")

    location_last_updated_at = get_safe_datetime(vehicle.location_last_updated_at, vehicle.timezone)
    vehicle_last_updated_at = get_safe_datetime(vehicle.last_updated_at, vehicle.timezone)
    dates = [vehicle_last_updated_at, location_last_updated_at]
    last_updated_at = max(dates)

    odometer_str = get_odometer_str(vehicle)
    if (
        MONITOR_INFINITE
        and MONITOR_FORCE_SYNC_WHEN_ODOMETER_DIFFERENT_LOCATION_WORKAROUND
        and MONITOR_FORCE_SYNC_COUNT < MONITOR_FORCE_SYNC_MAX_COUNT
        and len(list_prev_line) == 11
        and odometer_str != list_prev_line[5].strip()
    ):
        MONITOR_FORCE_SYNC_COUNT += 1
        logging.info(f"Forced sync, new odometer=[{odometer_str}], old_odometer=[{list_prev_line[5].strip()}]")
        MANAGER.check_and_force_update_vehicles(0)
        MANAGER.update_all_vehicles_with_cached_state()
        vehicle = MANAGER.vehicles[vehicle_id]
        odometer_str = get_odometer_str(vehicle)

    geocode = ""
    if USE_GEOCODE:
        if len(vehicle.geocode) > 0:
            geocode_name = vehicle.geocode[0]
            if geocode_name is not None and geocode_name != "":
                geocode = geocode_name.replace(",", ";")

    location_longitude = get_safe_float(vehicle.location_longitude)
    location_latitude = get_safe_float(vehicle.location_latitude)
    ev_driving_range = to_int(f"{vehicle.ev_driving_range}")

    ev_battery_percentage = vehicle.ev_battery_percentage
    if ev_battery_percentage is None:
        ev_battery_percentage = 100
    ev_battery_is_charging = get_safe_bool(vehicle.ev_battery_is_charging)
    ev_battery_is_plugged_in = get_safe_bool(vehicle.ev_battery_is_plugged_in)

    line = f"{last_updated_at}, {location_longitude}, {location_latitude}, {vehicle.engine_is_running}, {vehicle.car_battery_percentage}, {odometer_str}, {ev_battery_percentage}, {ev_battery_is_charging}, {ev_battery_is_plugged_in}, {geocode}, {ev_driving_range}"
    if "None, None" in line:
        logging.warning(f"Skipping Unexpected line: {line}")
        return True

    if line != prev_line:
        list_current_line = line.split(",")
        same = False
        if len(list_current_line) == 11 and len(list_prev_line) == 11:
            same = True
            for index, value in enumerate(list_current_line):
                if index != 0 and index != 9 and value != list_prev_line[index]:
                    same = False
                    break
        if not same:
            logging.info("Writing monitor.csv line")
            if TEST:
                send_monitor_csv_line_to_mqtt(prev_line)
                send_monitor_csv_line_to_domoticz(prev_line)
            else:
                send_monitor_csv_line_to_mqtt(line)
                send_monitor_csv_line_to_domoticz(line)
            writeln(filename, line)

    handle_daily_stats(vehicle, number_of_vehicles)
    handle_charging_info(vehicle, number_of_vehicles)
    vehicle_stats = [
        str(vehicle_last_updated_at),
        str(location_last_updated_at),
        line,
        "",
    ]
    return False

#Voor de scheduler een CSV die uitgelezen kan worden
def handle_charging_info(vehicle: Vehicle, number_of_vehicles: int) -> None:
    """Write charging-related info to monitor.charging.csv"""

    filename = "monitor.charging.csv"
    if number_of_vehicles > 1:
        filename = f"monitor.charging.{vehicle.VIN}.csv"

    charging_file = Path(filename)
    write_header = not charging_file.is_file()

    # Extract OffPeakTime
    offpeak = vehicle.data.get("Green", {}) \
                          .get("Reservation", {}) \
                          .get("OffPeakTime", {})

    start_hour = offpeak.get("StartHour", "")
    start_min = offpeak.get("StartMin", "")
    end_hour = offpeak.get("EndHour", "")
    end_min = offpeak.get("EndMin", "")
    mode = offpeak.get("Mode", "")

    # Plugged in?
    plugged = int(get_safe_bool(vehicle.ev_battery_is_plugged_in))

    # Remaining charge time
    est = vehicle.data.get("Green", {}) \
                      .get("ChargingInformation", {}) \
                      .get("Charging", {})

    remain_standard = est.get("RemainTime", "")
 
    # Compose CSV line
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    soc = vehicle.ev_battery_percentage
    line = f"{now}, {start_hour}, {start_min}, {end_hour}, {end_min}, {mode}, {plugged}, {remain_standard}, {soc}"

    with charging_file.open("a", encoding="utf-8") as file:
        if write_header:
            file.write(
                "datetime, StartHour, StartMin, EndHour, EndMin, Mode, Plugged, RemainMin, SOC\n"
            )
        file.write(line + "\n")


# ---------------- handle_exception ----------------
def handle_exception(ex: Exception, retries: int, stacktrace=False) -> tuple[int, str]:
    exception_str = str(ex)
    error_string = f"Exception: {exception_str}"
    logging.warning(error_string)
    if stacktrace and "Service Temporary Unavailable" not in exception_str:
        traceback.print_exc()
    retries = sleep_a_minute(retries)
    return retries, error_string


# ---------------- run_commands ----------------
def run_commands():
    """Run configured shell commands with timeout and error handling."""
    commands = MONITOR_EXECUTE_COMMANDS_WHEN_SOMETHING_WRITTEN_OR_ERROR.split(";")
    count = 0
    for command in commands:
        count += 1
        command = command.strip()
        if len(command) == 0:
            continue

        output_filename = f"command{count}.log"
        open_mode = "w"

        if ">>" in command:
            open_mode = "a"
            command = command.replace(">>", ">")

        if ">" in command:
            parts = command.split(">")
            command = parts[0].strip()
            output_filename = parts[1].strip()

        try:
            with open(output_filename, open_mode, encoding="utf-8") as outfile:
                process = subprocess.run(
                    command,
                    check=True,
                    shell=True,
                    stderr=subprocess.STDOUT,
                    stdout=outfile,
                    timeout=60
                )
            if process.returncode != 0:
                logging.error(f"Command failed: {command} (code {process.returncode})")
        except subprocess.TimeoutExpired:
            logging.error(f"Command timed out after 60s: {command}")
        except subprocess.CalledProcessError as e:
            logging.error(f"Command returned error code {e.returncode}: {command}")
        except Exception as ex:
            logging.error(f"Unexpected error running command: {command}")
            logging.error(str(ex))

# ---------------- Global Manager ----------------
MANAGER: typing.Union[VehicleManager, None] = None


# ---------------- handle_vehicles ----------------
def handle_vehicles(login: bool) -> bool:
    """handle vehicles"""
    global MANAGER, MONITOR_SOMETHING_WRITTEN_OR_ERROR
    retries = 15
    while retries > 0:
        error_string = ""
        try:
            if login:
                logging.info("Login using VehicleManager")
                MANAGER = VehicleManager(
                    region=int(REGION),
                    brand=int(BRAND),
                    username=USERNAME,
                    password=PASSWORD,
                    pin=PIN,
                    geocode_api_enable=USE_GEOCODE,
                    geocode_api_use_email=USE_GEOCODE_EMAIL,
                    geocode_provider=GEOCODE_PROVIDER,
                    geocode_api_key=GOOGLE_API_KEY,
                    language=LANGUAGE,
                    token=load_shared_token(),
                )

            if MANAGER:
                MANAGER.check_and_refresh_token()
                save_shared_token(MANAGER.token)
                MANAGER.update_all_vehicles_with_cached_state()
                error = False
                number_of_vehicles = len(MANAGER.vehicles)
                for vehicle_id, vehicle in MANAGER.vehicles.items():
                    if TEST:
                        set_vin("KMHKR81CPNU012345")
                    else:
                        set_vin(vehicle.VIN)
                    error = handle_one_vehicle(MANAGER, vehicle_id, number_of_vehicles)
                    if error:
                        error_string = "Error occurred in handle_one_vehicle()"
                        break

            if error or MANAGER is None:
                retries, error_string = handle_exception(Exception(error_string), retries)
            else:
                retries = -1
        except exceptions.AuthenticationError as ex:
            # Niet opnieuw proberen: herhaalde mislukte inlogs → Hyundai-blokkade
            error_string = f"Exception: {ex}"
            logging.warning(error_string)
            retries = 0
        except exceptions.RateLimitingError as ex:
            retries, error_string = handle_exception(ex, retries)
        except exceptions.NoDataFound as ex:
            retries, error_string = handle_exception(ex, retries)
        except exceptions.DuplicateRequestError as ex:
            retries, error_string = handle_exception(ex, retries)
        except exceptions.RequestTimeoutError as ex:
            retries, error_string = handle_exception(ex, retries)
        except exceptions.InvalidAPIResponseError as ex:
            retries, error_string = handle_exception(ex, retries, True)
        except exceptions.APIError as ex:
            retries, error_string = handle_exception(ex, retries, True)
        except exceptions.HyundaiKiaException as ex:
            retries, error_string = handle_exception(ex, retries, True)
        except Exception as ex:
            retries, error_string = handle_exception(ex, retries, True)

    error = retries != -1
    if error:
        logging.error(error_string)
        MONITOR_SOMETHING_WRITTEN_OR_ERROR = True
        try:
            filename = "monitor.lastrun"
            if MANAGER and MANAGER.vehicles and len(MANAGER.vehicles) > 1:
                filename = "monitor." + MANAGER.vehicles[0].VIN + ".lastrun"
            with open(filename, "a", encoding="utf-8") as file:
                file.write(f"{error_string}\n")
        except Exception as ex:
            retries, error_string = handle_exception(ex, retries, True)

    return error


# ---------------- monitor loop ----------------
def monitor():
    """monitor"""
    global MONITOR_SOMETHING_WRITTEN_OR_ERROR, MONITOR_FORCE_SYNC_COUNT
    current_time = datetime.now()
    prev_time = current_time - timedelta(days=1.0)
    not_done_once = True
    error_count = 1
    while not_done_once or MONITOR_INFINITE:
        not_done_once = False
        current_time = datetime.now()
        login = (error_count % 4 == 0) or not same_day(prev_time, current_time)
        MONITOR_SOMETHING_WRITTEN_OR_ERROR = False
        error = handle_vehicles(login)
        if error:
            logging.error(f"error count: {error_count}")
            error_count += 1
        else:
            error_count = 1
        if (len(MONITOR_EXECUTE_COMMANDS_WHEN_SOMETHING_WRITTEN_OR_ERROR) > 0) and (
            login or MONITOR_SOMETHING_WRITTEN_OR_ERROR
        ):
            logging.info("New data added or first run today or errors, running configured commands")
            run_commands()

        if MONITOR_INFINITE:
            if not same_day(prev_time, current_time):
                MONITOR_FORCE_SYNC_COUNT = 0
            prev_time = current_time
            sleep_seconds(MONITOR_INFINITE_INTERVAL_MINUTES * 60)


# ---------------- main entry ----------------
if __name__ == "__main__":
    monitor()