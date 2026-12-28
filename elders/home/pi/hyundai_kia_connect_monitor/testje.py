#!/usr/bin/env python3
import json
import configparser
from monitor_utils import get, get_bool, to_int, get_filepath
from hyundai_kia_connect_api import VehicleManager

def load_cfg():
    parser = configparser.ConfigParser()
    parser.read(get_filepath("monitor.cfg"))
    m = dict(parser.items("monitor", raw=True))
    return {
        "region": int(m["region"]),
        "brand": int(m["brand"]),
        "username": m["username"],
        "password": m["password"],
        "pin": m["pin"],
        "use_geocode": get_bool(m, "use_geocode", False),
        "use_geocode_email": get_bool(m, "use_geocode_email", False),
        "geocode_provider": to_int(get(m, "geocode_provider", "1")),
        "google_api_key": get(m, "google_api_key", ""),
        "language": m["language"],
    }

def dump(label, obj):
    print(f"\n=== {label} ===")
    try:
        print(json.dumps(obj, indent=4, ensure_ascii=False))
    except:
        print(obj)

def main():
    cfg = load_cfg()

    manager = VehicleManager(
        region=cfg["region"],
        brand=cfg["brand"],
        username=cfg["username"],
        password=cfg["password"],
        pin=cfg["pin"],
        geocode_api_enable=cfg["use_geocode"],
        geocode_api_use_email=cfg["use_geocode_email"],
        geocode_provider=cfg["geocode_provider"],
        geocode_api_key=cfg["google_api_key"] or None,
        language=cfg["language"],
    )

    manager.check_and_refresh_token()
    manager.update_all_vehicles_with_cached_state()

    for vid, vehicle in manager.vehicles.items():
        print("\n==============================")
        print(f"RAW JSON for vehicle: {vehicle.VIN}")
        print("==============================\n")

        dump("vehicle.data", vehicle.data)
        dump("vehicle.location", vehicle.location)

        # Afgeleide properties
        dump("odometer", vehicle.odometer)
        dump("ev_battery_percentage", vehicle.ev_battery_percentage)
        dump("ev_battery_is_charging", vehicle.ev_battery_is_charging)
        dump("ev_battery_is_plugged_in", vehicle.ev_battery_is_plugged_in)
        dump("car_battery_percentage (12V)", vehicle.car_battery_percentage)

if __name__ == "__main__":
    main()
