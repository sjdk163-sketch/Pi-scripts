import configparser
from datetime import datetime, timedelta
from hyundai_kia_connect_api import VehicleManager

def load_config():
    parser = configparser.ConfigParser()
    parser.read("monitor.cfg")   # zelfde directory
    return dict(parser.items("monitor", raw=True))

def safe_bool(value):
    if value is None:
        return False
    return bool(value)

def get_charge_end_time(vehicle):
    """
    Probeert de resterende laadtijd uit de API te halen.
    Als Hyundai/Kia het niet teruggeeft, return "".
    """
    try:
        ev_status = getattr(vehicle, "ev_status", None)
        print(ev_status)
        if not ev_status:
            return ""

        # Sommige modellen geven dit terug als dict:
        # "remainChargeTime": {"value": 45, "unit": "min"}
        if "remainChargeTime" in ev_status:
            rct = ev_status["remainChargeTime"]
            if isinstance(rct, dict) and "value" in rct:
                minutes = int(rct["value"])
                end_dt = datetime.now() + timedelta(minutes=minutes)
                return end_dt.strftime("%Y-%m-%d %H:%M")
    except:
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

if __name__ == "__main__":
    main()
