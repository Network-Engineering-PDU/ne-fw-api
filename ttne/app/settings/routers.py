import os
from datetime import datetime as dt
from typing import List, Union

from fastapi import APIRouter, HTTPException, Response, File, UploadFile
from starlette.concurrency import run_in_threadpool

from ttne.server import PDU
from ttne import datetime_config, ntp_config
from ttne import license as pdu_license
from ttne.config import Config
from ttne.sn_pn_generator import *
from . import models, functions
from .. import gateway_helper

PDU_INFO_FILE = "/home/root/.ne/pdu_info"

def _load_pdu_info() -> float:
    try:
        with open(PDU_INFO_FILE, "r") as f:
            value = f.read().strip()
            if value:
                return float(value)
    except (FileNotFoundError, OSError, ValueError):
        pass
    return 32.0


def _save_pdu_info(rated_current: float):
    try:
        os.makedirs(os.path.dirname(PDU_INFO_FILE), exist_ok=True)
        with open(PDU_INFO_FILE, "w") as f:
            f.write(str(rated_current))
    except OSError:
        pass


MODULE_NAME = "settings"

router = APIRouter(
    prefix="/" + MODULE_NAME,
    tags=[MODULE_NAME],
    responses={404: {"description": "Not found", "module": MODULE_NAME}},
)

@router.get("/system-info")
async def get_system_info() -> models.SystemInfo:
    lan_mac = await functions.get_mac_address()
    iface_en = await functions.get_iface_en()
    ip = await functions.get_ip(iface_en)
    uptime = functions.uptime()
    sn, pn = read_snpn()
    return models.SystemInfo(
        product_pn=pn,
        product_sn=sn,
        lan_mac=lan_mac,
        ip=ip,
        uptime=uptime,
        sw_version=functions.get_software_version(),
    )

@router.get("/snmp-nms")
async def get_snmp_nms() -> models.SnmpNms:
    name, contact, location = await functions.read_snmp_nms()
    if name or contact or location:
        return models.SnmpNms(system_name=name, system_contact=contact, system_location=location)
    return models.SnmpNms()


@router.get("/ntp", response_model=models.NtpStatus)
async def get_ntp_settings():
    settings = ntp_config.load_settings()
    settings.update(await ntp_config.service_status())
    return settings


@router.put("/ntp", response_model=models.NtpStatus)
async def put_ntp_settings(data: models.NtpSettings, response: Response):
    settings = data.dict()
    if not await ntp_config.apply_settings(settings):
        response.status_code = 500
    settings.update(await ntp_config.service_status())
    return settings

@router.get("/datetime", response_model=models.DateTimeStatus)
async def get_datetime_settings():
    return await datetime_config.status()


@router.put("/datetime", response_model=models.DateTimeStatus)
async def put_datetime_settings(data: models.DateTimeSettings):
    datetime_config.save_settings(data.dict())
    return await datetime_config.status()


@router.put("/datetime/clock", response_model=models.DateTimeStatus)
async def put_datetime_clock(data: models.ClockTime):
    if ntp_config.load_settings()["enabled"]:
        raise HTTPException(status_code=409,
                            detail="Turn off NTP to set the time by hand")
    settings = datetime_config.load_settings()
    if not await datetime_config.set_clock(data.local_time,
                                           settings["timezone"]):
        raise HTTPException(status_code=500, detail="Could not set the time")
    return await datetime_config.status()

@router.put("/snmp-nms")
async def put_snmp_nms(data: models.SnmpNms):
    await functions.write_snmp_nms(data.system_name, data.system_contact, data.system_location)

@router.post("/swupdate")
async def post_swupdate(data: models.SWUpdate, response: Response):
    result = functions.update(data.filename)
    if result.get("error"):
        response.status_code = 409
    return result

@router.post("/system-reboot")
async def post_system_reboot():
    functions.reboot()

@router.post("/factory-reset")
async def post_factory_reset():
    functions.factory_reset()

pdu_profiles = [
    models.PduProfile(id=1, datetime=dt.now().strftime("%Y-%m-%d %H:%M:%S"))
]
profile_index = 1

@router.get("/pdu-profiles")
async def get_pdu_profiles() -> List[models.PduProfile]:
    return pdu_profiles

@router.get("/pdu-profiles/{profile_id}")
async def get_pdu_profiles_id(profile_id: int, response: Response) -> Union[models.PduProfile, None]:
    for profile in pdu_profiles:
        if profile.id == profile_id:
            return profile
    response.status_code = 404

@router.post("/pdu-profiles")
async def post_pdu_profile():
    global profile_index
    profile_index += 1
    pdu_profiles.append(models.PduProfile(id=profile_index, datetime=dt.now().strftime("%Y-%m-%d %H:%M:%S")))

@router.delete("/pdu-profiles/{profile_id}")
async def delete_pdu_profile_id(profile_id: int, response: Response):
    for profile in list(pdu_profiles):
        if profile.id == profile_id:
            pdu_profiles.remove(profile)
            return
    response.status_code = 404
    return

@router.post("/ca-cert")
async def post_ca_cert(file: bytes = File()):
    await functions.ca_cert(file)

@router.post("/ca-key")
async def post_ca_key(file: bytes = File()):
    await functions.ca_key(file)

pdu_info_state = models.PduInfo(
    outlet_count=len(PDU.get_om()),
    rated_current=_load_pdu_info(),
    controller="VAR-SOM-MX7",
    type="SMART_PDU"
)

@router.get("/pdu-info")
async def get_pdu_info() -> models.PduInfo:
    pdu_info_state.outlet_count = len(PDU.get_om())
    return pdu_info_state

@router.put("/pdu-info")
async def put_pdu_info(data: models.PduInfoUpdate) -> models.PduInfo:
    pdu_info_state.rated_current = data.rated_current
    _save_pdu_info(pdu_info_state.rated_current)
    return pdu_info_state

@router.post("/start-scan")
async def post_start_scan():
# async def post_start_scan() -> models.StartScanRsp:
    success = await functions.start_scan()
    return models.StartScanRsp(success=success)

@router.post("/stop-scan")
async def post_stop_scan() -> models.StopScanRsp:
    success = await gateway_helper.stop_scan()
    return models.StopScanRsp(success=success)

@router.put("/license")
async def put_license(data: models.LicenseFile) -> models.License:
    """Install a licence file. 422 with the reason
    (invalid, signature, serial or expired) when it is refused."""
    try:
        return models.License(**(await functions.write_license(data.license)))
    except pdu_license.LicenseError as exc:
        raise HTTPException(status_code=422,
                            detail={"reason": exc.reason, "message": str(exc)})

@router.get("/license")
async def get_license() -> models.License:
    return models.License(**(await functions.read_license_info()))

@router.post("/start-ssh")
async def post_start_ssh():
    await functions.start_ssh()

@router.post("/stop-ssh")
async def post_stop_ssh():
    await functions.stop_ssh()

@router.post("/start-snmp")
async def post_start_snmp(response: Response):
    if not await functions.start_snmp():
        response.status_code = 500

@router.post("/stop-snmp")
async def post_stop_snmp(response: Response):
    if not await functions.stop_snmp():
        response.status_code = 500

@router.post("/start-modbus")
async def post_start_modbus(response: Response):
    if not await functions.start_modbus():
        response.status_code = 500

@router.post("/stop-modbus")
async def post_stop_modbus(response: Response):
    if not await functions.stop_modbus():
        response.status_code = 500

@router.get("/bluetooth")
async def get_bluetooth() -> models.BluetoothStatus:
    status = await functions.get_bluetooth_status()
    return models.BluetoothStatus(**status)

@router.put("/bluetooth")
async def put_bluetooth(data: models.BluetoothSettings):
    await functions.set_bluetooth_settings(data)

@router.post("/start-bluetooth")
async def post_start_bluetooth():
    await functions.start_bluetooth()

@router.post("/stop-bluetooth")
async def post_stop_bluetooth():
    await functions.stop_bluetooth()

@router.post("/bluetooth/scan/start")
async def post_start_bluetooth_scan():
    await functions.start_bluetooth_scan()

@router.post("/bluetooth/scan/stop")
async def post_stop_bluetooth_scan():
    await functions.stop_bluetooth_scan()

@router.post("/bluetooth/devices/{mac}/{action}")
async def post_bluetooth_device_action(mac: str, action: str, response: Response):
    success = await functions.bluetooth_device_action(mac, action)
    if not success:
        response.status_code = 400

@router.post("/bluetooth/pairing/{action}")
async def post_bluetooth_pairing_action(action: str, response: Response):
    if action not in ("accept", "refuse"):
        response.status_code = 400
        return
    success = await functions.bluetooth_pairing_response(action == "accept")
    if not success:
        response.status_code = 400

def _modbus_response(settings: dict) -> models.Modbus:
    return models.Modbus(
        **settings, rtu_port_control=Config.MODBUS_RTU_PORT_CONTROL)


@router.put("/modbus")
async def put_modbus_settings(data: models.Modbus) -> models.Modbus:
    # Only the fields sent change; the rest keep their stored values, so a
    # client that knows only the address can't reset the other settings.
    settings = await functions.read_modbus_settings()
    settings.update(data.dict(exclude_unset=True))
    settings["rtu_port_control"] = Config.MODBUS_RTU_PORT_CONTROL
    error = models.modbus_settings_error(settings)
    if error is not None:
        raise HTTPException(status_code=422, detail=error)
    await functions.write_modbus_settings(settings)
    await functions.restart_modbus()
    return _modbus_response(await functions.read_modbus_settings())

@router.get("/modbus")
async def get_modbus_settings() -> models.Modbus:
    return _modbus_response(await functions.read_modbus_settings())


@router.get("/update-status")
async def get_update_status(refresh: bool = False) -> models.UpdateStatus:
    status = await run_in_threadpool(functions.get_update_status, refresh=refresh)
    return models.UpdateStatus(**status)


@router.put("/update-settings")
async def put_update_settings(data: models.UpdateSettings):
    try:
        functions.set_update_settings(
            data.auto_update,
            data.update_server,
            data.check_interval_hours,
            data.ota_enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/update-confirm")
async def post_update_confirm(data: models.UpdateConfirm):
    functions.confirm_update(data.confirm)


@router.post("/ota-check-now")
async def post_ota_check_now():
    return await run_in_threadpool(functions.run_ota_check_now)
