import configparser
from hyundai_kia_connect_api import VehicleManager

def load_config():
    parser = configparser.ConfigParser()
    parser.read("monitor.cfg")
    return dict(parser.items("monitor", raw=True))

def get_charging_schedule(vehicle):
    """
    Leest het laadschema uit:
    vehicle.data["Green"]["Reservation"]["OffPeakTime"]
    """

    mode_map = {
        0: "Uitgeschakeld",
        1: "Laden binnen tijdsvenster",
        2: "Voorkeur voor tijdsvenster",
        3: "Geforceerd laden binnen tijdsvenster"
    }

    try:
        offpeak = vehicle.data["Green"]["Reservation"]["OffPeakTime"]

        start_h = offpeak.get("StartHour")
        start_m = offpeak.get("StartMin")
        end_h = offpeak.get("EndHour")
        end_m = offpeak.get("EndMin")
        mode = offpeak.get("Mode", 0)

        return {
            "start": f"{start_h:02d}:{start_m:02d}",
            "end": f"{end_h:02d}:{end_m:02d}",
            "mode": mode,
            "mode_description": mode_map.get(mode, "Onbekende modus")
        }

    except Exception as e:
        print("Kon laadschema niet vinden:", e)
        return None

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

    # Plug-status
    plugged = bool(vehicle.ev_battery_is_plugged_in)

    # Laadschema
    schedule = get_charging_schedule(vehicle)

    print("---- Ioniq 5 Laadschema ----")
    if schedule:
        print(f"Starttijd: {schedule['start']}")
        print(f"Eindtijd:  {schedule['end']}")
        print(f"Modus:     {schedule['mode_description']} (code {schedule['mode']})")
    else:
        print("Geen laadschema gevonden.")

    print("\n---- Aangesloten status ----")
    print(f"Aangesloten op lader: {plugged}")

if __name__ == "__main__":
    main()
