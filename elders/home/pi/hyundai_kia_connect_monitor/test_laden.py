import configparser
from datetime import datetime, timedelta
from hyundai_kia_connect_api import VehicleManager

def load_config():
    parser = configparser.ConfigParser()
    parser.read("monitor.cfg")
    return dict(parser.items("monitor", raw=True))

def safe_bool(value):
    if value is None:
        return False
    return bool(value)

def get_charge_end_time(vehicle):
    """
    Leest remainChargeTime uit de ruwe API-data.
    Hyundai geeft GEEN eindtijd terug, alleen resterende minuten.
    """
    try:
        ev_status = vehicle.raw_data["vehicleStatus"]["evStatus"]
        print(ev_status)
        # Voorbeeld:
        # "remainChargeTime": {"value": 47, "unit": 1}
        rct = ev_status.get("remainChargeTime")
        print(rct)

        if isinstance(rct, dict) and "value" in rct:
            minutes = int(rct["value"])
            end_dt = datetime.now() + timedelta(minutes=minutes)
            return end_dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass

    return ""

def main():
    cfg = load_config()

    manager = VehicleManager(
        region=int(cfg["region"]),
        brand=int(cfg["brand"]),
        username=cfg["username"],
        password=cfg["password"],
        pin=cfg["pin"],
        geocode_api_enable=False,
        language=cfg["language"],
    )

    manager.check_and_refresh_token()
    manager.update_all_vehicles_with_cached_state()

    vehicle_id, vehicle = next(iter(manager.vehicles.items()))

    plugged = safe_bool(vehicle.ev_battery_is_plugged_in)
    charging = safe_bool(vehicle.ev_battery_is_charging)
    charge_end_time = get_charge_end_time(vehicle)

    print("---- Ioniq 5 laadstatus ----")
    print(f"Aan de lader: {plugged}")
    print(f"Bezig met laden: {charging}")
    print(f"Verwachte eindtijd: {charge_end_time or 'Niet beschikbaar'}")
    print("Resterende laadtijd (min):", vehicle.ev_estimated_current_charge_duration)

    print(dir(vehicle))


if __name__ == "__main__":
    main()
