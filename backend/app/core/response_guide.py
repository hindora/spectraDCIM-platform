"""What an operator does about an alarm (ISA-18.2 alarm response).

ISA-18.2 asks that every alarm carry, from its rationalisation, the
consequence of not acting, the corrective action and the time available to
respond. The alarm detail shows these three under the alarm's name, so the
person looking at "chiller high pressure" at 3 am is told what it costs and
where to put their hands, not only what tripped.

STATUS OF THE TEXT. Every entry here is a DRAFT written from general data
centre practice (ASHRAE TC 9.9 thermal guidance, NFPA 72/75/2001 for fire,
vendor operating practice for UPS, generators and chillers). None of it is a
site procedure, and no entry has been reviewed by the people who run a site.
`REVIEWED` names the alarm types somebody has signed off; the API says which
is which and the detail labels unreviewed guidance as a draft. Do not add a
type to `REVIEWED` because the wording looks right.

`respond_within_min` is the time an operator has before the consequence
starts to land, not a target for closing the alarm. 0 means now.
"""

from __future__ import annotations

from typing import Any

from app.core import alert_taxonomy as tax

#: alarm types whose text a site owner has reviewed. Empty on purpose.
REVIEWED: frozenset[str] = frozenset()

# (consequence if nothing is done, what to do, minutes available)
_G = tuple[str, str, int | None]

_HOT_AIR: _G = (
    "Equipment keeps drawing air above its rated intake. Fans run flat out, CPUs throttle, "
    "and servers shut themselves down to protect the hardware.",
    "Check the room's cooling units and chilled water first: one hot rack is airflow "
    "(blanking panels, a blocked tile, a failed unit nearby); a whole room is the plant. "
    "If it keeps rising, shed or move load before the hardware trips.",
    10)
_WARM_AIR: _G = (
    "Not yet harmful. Left to rise it becomes a critical intake temperature and thermal "
    "shutdowns.",
    "Look at the trend and at the neighbouring racks. Rising across the room: check the "
    "cooling units and plant. One rack only: check airflow at that rack.",
    30)
_COLD_AIR: _G = (
    "Overcooling wastes energy and, near the dew point, risks condensation on equipment.",
    "Check the cooling unit's supply setpoint and valve position; a valve stuck open or a "
    "setpoint changed by hand is the usual cause.",
    120)
_HUMID_HIGH: _G = (
    "Sustained high humidity leads to condensation and corrosion on boards and connectors.",
    "Check the humidification and dehumidification of the room's cooling units, door seals "
    "and any outside-air path. Compare with the dew point alarms for the same room.",
    60)
_HUMID_LOW: _G = (
    "Dry air raises the risk of electrostatic discharge when equipment is handled.",
    "Check the humidifier of the room's cooling units and its water supply. Avoid handling "
    "boards without ESD protection until it recovers.",
    240)
_DEW: _G = (
    "Surfaces colder than the dew point collect water: chilled-water pipes, cold plates, "
    "and the equipment under them.",
    "Check for water on pipework and CDUs in the room, raise the chilled-water or coolant "
    "supply temperature above the dew point, and find the moisture source.",
    30)
_AIRFLOW_LOW: _G = (
    "Less air reaches the equipment than it needs; intake temperatures climb behind it.",
    "Check the cooling unit's fans and filters, floor tiles and containment doors on that "
    "aisle. A dirty filter or a failed fan is the common cause.",
    30)
_AIRFLOW_HIGH: _G = (
    "Usually energy waste; occasionally a sign that fans are compensating for a fault.",
    "Check fan speed setpoints and the differential pressure control of the aisle.",
    240)
_CPU_TEMP: _G = (
    "The processor throttles, then the server powers itself off to protect the chip.",
    "Check the server's intake temperature and its fans. Hot intake: this is a room "
    "problem, follow the cooling alarms. Normal intake: a failed fan or a blocked heatsink "
    "on this server.",
    10)
_CPU_LOAD: _G = (
    "Applications on this server slow down or time out. The hardware is not at risk.",
    "Tell the system's owner. Check what is consuming the CPU; if the load is expected, "
    "this is a capacity matter, not a fault.",
    60)
_UPS_BATT: _G = (
    "The UPS may not carry the load through the next utility disturbance.",
    "Do not rely on this UPS for ride-through. Check the battery string and charger at "
    "the UPS, confirm the redundant path is healthy, and call the UPS service contractor.",
    60)
_UPS_INPUT: _G = (
    "The UPS may transfer to battery; repeated excursions wear the batteries.",
    "Check the utility feed and upstream switchgear. If it persists, confirm the generator "
    "is available and in auto.",
    15)
_GEN_NOT_READY: _G = (
    "The generator may fail to start or to run when utility power is lost.",
    "Treat the site as without backup generation until this is cleared. Inspect the set "
    "and call the generator service contractor.",
    60)
_FUEL_LOW: _G = (
    "Generator runtime is shorter than the site's design autonomy.",
    "Order fuel. Check the tank level by hand to rule out a gauge fault and look for a leak "
    "or an unrecorded run.",
    240)
_XFMR_HOT: _G = (
    "Insulation ages fast above rated temperature; a transformer trip drops everything it "
    "feeds.",
    "Check the transformer's load and its cooling fans. Shed or transfer load if it is "
    "overloaded and call the electrical contractor.",
    30)
_PDU_LOAD: _G = (
    "The upstream breaker trips on overload and every device on that strip loses a feed.",
    "Do not plug in anything more. Move load to the rack's other PDU or another circuit, "
    "and check that each phase is balanced.",
    30)
_COLLECTOR: _G = (
    "Devices this collector polls are not being read: their alarms and readings are stale.",
    "Open System Status, check the collector's host and its logs, and restart the collector "
    "if it is hung. Readings resume on their own once it is back.",
    30)
_PIPELINE: _G = (
    "Readings and alarms arrive late or not at all. The console may be showing the past.",
    "Open System Status and check the ingest workers, Redis and the database. Do not trust "
    "a quiet console until this clears.",
    15)
_DISCOVERY: _G = (
    "The inventory no longer matches what is on the network.",
    "Confirm on the floor whether the device was moved, replaced or removed, then correct "
    "the asset record.",
    None)
_CHILLER: _G = (
    "The chiller trips or loses capacity. Chilled-water temperature rises, and room and "
    "intake temperatures follow within minutes.",
    "Confirm the standby chiller has started and is carrying load. Check condenser water "
    "flow, tower fans and the strainer on the tripped unit before resetting it. With no "
    "chiller running, shed IT load now and call the mechanical contractor.",
    5)
_CRAH: _G = (
    "The room loses part of its cooling; intake temperatures rise on the racks it serves.",
    "Check that the other units in the room have picked up the load. Inspect this unit: "
    "fans, chilled-water valve, filter, local alarm panel.",
    15)
_VALVE: _G = (
    "Supply temperature swings; cooling is unstable and the actuator wears.",
    "Check the valve actuator and its control loop tuning. Put the valve in hand at a "
    "fixed position if the room temperature is being affected.",
    120)
_FIRE_LIFE: _G = (
    "A fire, or a release of extinguishing agent, in an occupied technical space.",
    "Follow the site fire procedure. Confirm the room is evacuated, do not enter during or "
    "after a gas release until it is declared safe, and call the fire service.",
    0)
_FIRE_PANEL: _G = (
    "Part of the fire detection or suppression system may not work when needed.",
    "Read the fire panel for the zone and the cause, restore it, and call the fire system "
    "contractor if it does not reset.",
    60)

GUIDE: dict[str, _G] = {
    # --- environmental ---------------------------------------------------------
    "inlet_temp_critical": _HOT_AIR, "ambient_temp_critical": _HOT_AIR,
    "sensor_ambient_temp_critical": _HOT_AIR, "rack_hot_spot": _HOT_AIR,
    "inlet_temp_high": _WARM_AIR, "ambient_temp_high": _WARM_AIR,
    "sensor_ambient_temp_high": _WARM_AIR, "sensor_mid_temp_high": _WARM_AIR,
    "sensor_outlet_temp_high": _WARM_AIR, "pdu_temp_high": _WARM_AIR,
    "inlet_rate_of_change": (
        "A fast rise usually means cooling has just been lost; the absolute limit follows.",
        "Check the cooling units and plant now, before the high-temperature alarms arrive.",
        10),
    "inlet_temp_low": _COLD_AIR, "ambient_temp_low": _COLD_AIR,
    "humidity_high": _HUMID_HIGH, "humidity_alert": _HUMID_HIGH, "humidity_critical": _HUMID_HIGH,
    "sensor_high_humidity": _HUMID_HIGH, "sensor_critical_humidity": _HUMID_HIGH,
    "pdu_humidity_high": _HUMID_HIGH,
    "humidity_low": _HUMID_LOW, "sensor_low_humidity": _HUMID_LOW,
    "dew_point_high": _DEW, "dew_point_alert": _DEW, "dew_point_critical": _DEW,
    "dew_point_low": _HUMID_LOW,
    "airflow_low": _AIRFLOW_LOW, "sensor_low_airflow": _AIRFLOW_LOW, "airflow_alert": _AIRFLOW_LOW,
    "airflow_high": _AIRFLOW_HIGH, "sensor_high_airflow": _AIRFLOW_HIGH,
    "hydrogen_high": (
        "Hydrogen from charging batteries is accumulating; it is explosive at 4 % in air.",
        "Check the battery room ventilation is running. Look for a battery on overcharge.",
        30),
    "hydrogen_critical": (
        "Hydrogen is approaching a concentration that can ignite.",
        "Ventilate the battery room, remove ignition sources, keep people out, and isolate "
        "the charger if it is safe to do so. Follow the site emergency procedure.",
        0),
    "smoke_detected": _FIRE_LIFE,
    "water_leak": (
        "Water under the floor or at equipment reaches power and cabling.",
        "Go to the sensor's location, find and isolate the source (chilled-water pipework, "
        "a CDU, a condensate drain, the roof), and protect equipment below it.",
        10),
    # --- cooling ---------------------------------------------------------------
    "chiller_high_pressure": _CHILLER, "chiller_flow_loss": _CHILLER,
    "chiller_chw_over_setpoint": (
        "Chilled water is warmer than the cooling units are sized for; rooms warm behind it.",
        "Check how many chillers are running against the load, and each one's capacity and "
        "condenser conditions. Stage on another chiller if one is available.",
        15),
    "chiller_condenser_rising": (
        "Head pressure climbs with condenser temperature until the chiller trips on high "
        "pressure.",
        "Check tower fans, condenser water pumps and flow, and the tower basin level, before "
        "the chiller trips.",
        15),
    "chiller_low_delta_t": (
        "The plant moves more water for the same cooling: pumps and chillers run inefficiently.",
        "Check for bypassing: cooling-unit valves stuck open, a bypass valve, or too many "
        "pumps running.",
        240),
    "chiller_short_cycling": (
        "Frequent starts wear the compressor and can lock the chiller out.",
        "Check the load against the chiller's minimum, the staging setpoints and the "
        "anti-recycle timer.",
        120),
    "cooling_unit_fault": _CRAH, "cooling_airflow_loss": _CRAH, "cooling_degraded": _CRAH,
    "crah_supply_over_setpoint": _CRAH,
    "cooling_filter_dirty": (
        "Airflow falls as the filter loads; the unit loses capacity.",
        "Replace the filter at the next opportunity; sooner if the unit's airflow or the "
        "room temperature is already affected.",
        None),
    "cooling_leak": (
        "Water or coolant is escaping near powered equipment, and the loop is losing fluid.",
        "Go to the unit, isolate the leak, and protect equipment below. Check the loop "
        "pressure and make-up.",
        10),
    "cooling_low_flow": (
        "The loop carries less heat away; supply temperature rises downstream.",
        "Check the pumps, strainers and isolation valves on that loop.",
        15),
    "crah_low_delta_t": (
        "The unit is moving air or water without removing much heat: wasted capacity.",
        "Check the valve, the coil and whether air is bypassing the racks.",
        240),
    "crah_valve_hunting": _VALVE, "valve_hunting": _VALVE, "valve_position_mismatch": _VALVE,
    "cdu_condensation_risk": _DEW,
    "cdu_facility_starved": (
        "The CDU cannot reject its heat; liquid-cooled racks overheat within minutes.",
        "Check facility water supply to the CDU: valves, flow and temperature. Reduce load "
        "on the racks it serves if supply cannot be restored quickly.",
        5),
    "pump_failed_to_prove": (
        "The pump was commanded on and no flow was proven; the loop it serves is not "
        "circulating.",
        "Confirm the standby pump has started. Check the pump's breaker, drive and "
        "coupling, and the flow switch itself.",
        10),
    "tower_basin_imbalance": (
        "One basin overflows while another starves its pump.",
        "Check the equaliser line and the make-up valves between tower cells.",
        120),
    "tower_fan_saturated": (
        "The tower is at full fan speed and cannot reject more heat; condenser temperature "
        "rises from here.",
        "Check all tower cells are running and clean. On a hot day, expect chiller capacity "
        "to fall and plan load accordingly.",
        60),
    "makeup_water_low": (
        "The towers lose water faster than it is replaced; evaporative cooling stops when "
        "the basins empty.",
        "Check the make-up supply and tank level, and arrange a water delivery if stored.",
        240),
    "makeup_water_critical": (
        "The cooling towers are close to running dry; the chillers trip when they do.",
        "Restore make-up water now: check the supply valve and tank, and arrange an "
        "emergency delivery.",
        30),
    "cascade_incident": (
        "A cooling failure is spreading to the equipment it serves.",
        "Open the incident: it names the cause and lists every room and device affected. "
        "Work on the cause, not the individual consequences.",
        5),
    # --- power -----------------------------------------------------------------
    "ups_on_battery": (
        "The load is running on batteries. When they are exhausted, everything on this UPS "
        "drops unless the generator or utility has returned.",
        "Check the utility feed and confirm the generator has started and the transfer "
        "switch has transferred. Watch the remaining runtime; begin an orderly shutdown if "
        "no source is coming back.",
        2),
    "ups_low_battery": (
        "Minutes of runtime remain before the load drops.",
        "Restore an input source now, or shut down the load in order of importance.",
        0),
    "ups_battery_failure": _UPS_BATT, "ups_battery_low_health": _UPS_BATT,
    "ups_charger_failure": _UPS_BATT, "ups_rectifier_failure": _UPS_BATT,
    "battery_temp_high": _UPS_BATT,
    "battery_temp_critical": (
        "A battery in thermal runaway can vent, burn, or explode.",
        "Keep people clear, isolate the charger if it is safe, check the battery room "
        "cooling and ventilation, and follow the site emergency procedure.",
        0),
    "ups_bypass_active": (
        "The load is fed straight from the utility with no battery protection.",
        "Find out why: maintenance, overload or an inverter fault. Return to inverter as "
        "soon as it is safe.",
        30),
    "ups_output_overload": (
        "The UPS transfers to bypass or shuts down, dropping protection for the load.",
        "Reduce the load on this UPS now; check what was added recently.",
        10),
    "ups_phase_failure": _UPS_INPUT, "ups_input_voltage_high": _UPS_INPUT,
    "ups_input_voltage_low": _UPS_INPUT, "ups_frequency_out_range": _UPS_INPUT,
    "ats_source_lost": (
        "One source is gone; the load has no alternate if the remaining source fails.",
        "Confirm which source is carrying the load and why the other was lost.",
        10),
    "ats_fail_to_transfer": (
        "The load stays on a failed or failing source and will drop when the UPS batteries "
        "are exhausted.",
        "Go to the transfer switch. Transfer by hand following the site switching "
        "procedure, by a person authorised to do so.",
        2),
    "ats_not_in_auto": (
        "The switch will not transfer on its own when the source fails.",
        "Find out who took it out of auto and why. Return it to auto when work is complete.",
        60),
    "ats_transfer_emergency": (
        "The site is on its emergency source. Runtime is now limited by fuel.",
        "Confirm the generator is carrying the load steadily, check fuel, and find out why "
        "the normal source was lost.",
        10),
    "ats_transfer_rate": (
        "Repeated transfers wear the switch and disturb the load.",
        "Check the stability of the normal source and the switch's transfer settings.",
        120),
    "generator_battery_failure": _GEN_NOT_READY, "generator_low_coolant": _GEN_NOT_READY,
    "generator_overcrank": (
        "The generator tried to start and did not. There is no backup generation.",
        "Do not keep cranking. Check fuel supply, the starting battery and the engine "
        "controller's fault, and call the generator service contractor.",
        10),
    "generator_temp_high": (
        "The engine shuts down on high temperature and the load loses its emergency source.",
        "Check coolant level, radiator airflow and the load on the set.",
        10),
    "generator_low_fuel": _FUEL_LOW, "bulk_fuel_low": _FUEL_LOW,
    "bulk_fuel_critical": (
        "Fuel is below the reserve needed to ride through an outage.",
        "Arrange an emergency fuel delivery now.",
        60),
    "generator_fuel_loss": (
        "Fuel is leaving a tank whose engine is not running: a leak, theft, or a faulty "
        "gauge. Runtime is being lost and a spill may be under way.",
        "Check the tank and its pipework on site for a leak, then the gauge. Compare with "
        "the last delivery and run records.",
        60),
    "switchgear_breaker_trip": (
        "Everything fed by that breaker has lost a supply path.",
        "Do not reclose until the cause is known. Check what it feeds, look for a fault "
        "downstream, and call the electrical contractor.",
        10),
    "switchgear_bus_fault": (
        "A bus fault can take out a whole section of the board and is a safety hazard.",
        "Keep people away from the switchgear. Call the electrical contractor; do not "
        "attempt to re-energise.",
        0),
    "transformer_oil_temp_high": _XFMR_HOT, "transformer_winding_temp_high": _XFMR_HOT,
    "transformer_oil_temp_critical": _XFMR_HOT, "transformer_winding_temp_critical": _XFMR_HOT,
    "pdu_load_high": _PDU_LOAD, "pdu_load_critical": _PDU_LOAD, "power_load_high": _PDU_LOAD,
    # --- IT equipment ------------------------------------------------------------
    "cpu_temp_high": _CPU_TEMP, "cpu_temp_critical": _CPU_TEMP,
    "cpu_high": _CPU_LOAD, "cpu_high_usage": _CPU_LOAD, "cpu_saturated": _CPU_LOAD,
    "cpu_sustained": _CPU_LOAD, "server_cpu_saturated": _CPU_LOAD,
    "memory_high": _CPU_LOAD, "memory_high_usage": _CPU_LOAD,
    "disk_high": (
        "The volume fills; applications fail to write and may stop.",
        "Tell the system's owner; free or extend space.",
        120),
    "fan_failure": (
        "The device runs hotter; with more than one fan lost it shuts down.",
        "Replace the fan module. Check the device's temperatures in the meantime.",
        120),
    "psu_failure": (
        "The device is on its remaining power supply with no redundancy.",
        "Check the cord, the PDU outlet and its breaker; replace the supply if it has failed.",
        120),
    "predicted_failure": (
        "The component is expected to fail; when it does the device degrades or stops.",
        "Schedule the replacement before it fails and tell the system's owner.",
        None),
    "rack_failure": (
        "Every device in the rack is affected.",
        "Check the rack's power feeds and its top-of-rack switch first.",
        10),
    "device_restarted": (
        "The device rebooted. Services on it were interrupted.",
        "Find out whether it was planned. Unplanned: check its power, temperature and logs.",
        None),
    "server_power_off": (
        "The server is off; whatever ran on it is down.",
        "Find out whether it was planned. Unplanned: check its power feeds and whether it "
        "shut down on temperature.",
        30),
    "server_power_on": ("None. Recorded for the audit trail.", "No action needed.", None),
    # --- network -----------------------------------------------------------------
    "link_down": (
        "Traffic on this link is lost or running on a redundant path with no spare.",
        "Check both ends named in the alarm: the cable, the optics and whether either "
        "device restarted.",
        15),
    "link_flap": (
        "An unstable link causes packet loss and routing churn.",
        "Check the cable and optics at both ends; shut the port if it is disturbing the "
        "network and a redundant path exists.",
        30),
    "bgp_session_down": (
        "Routes learned over this session are withdrawn; traffic reroutes or is dropped.",
        "Check the link under the session and the peer device, then the session's "
        "configuration.",
        15),
    "if_errors_high": (
        "Corrupted frames are being dropped: slow or failing connections.",
        "Clean or replace the optics and cable on this port.",
        120),
    "if_discards_high": (
        "The port is dropping traffic, usually from congestion.",
        "Check the port's utilisation and queueing; this is often a capacity matter.",
        120),
    # --- visibility --------------------------------------------------------------
    "endpoint_unreachable": (
        "The device is not answering: its readings are stale and its alarms will not arrive.",
        "Check whether the device is powered and on the management network. One device: "
        "the device. Many at once: the management switch or the collector.",
        30),
    "telemetry_stale": (
        "The last reading from this device is old; the console is showing its past.",
        "Check the device answers on its management address and that its collector is "
        "running.",
        60),
    "datapoint_missing": (
        "One reading the platform expects from this device is not arriving.",
        "Check the device supports that reading and that its sensor is fitted and healthy.",
        None),
    "auth_failure": (
        "The platform's credentials for this device are refused, so it cannot be read.",
        "Check whether the device's credentials were changed, and update them in the "
        "platform. Repeated failures from an unknown source are a security matter.",
        60),
    "collector_stale": _COLLECTOR, "collector_degraded": _COLLECTOR,
    "collector_misconfigured": _COLLECTOR, "collector_capacity_high": _COLLECTOR,
    "collector_duplicate": _COLLECTOR, "collector_outdated": _COLLECTOR,
    "assignment_stale": _COLLECTOR, "pool_below_min_members": _COLLECTOR,
    "pool_rate_budget_exceeded": _COLLECTOR,
    "ingest_lag_high": _PIPELINE, "ingest_stalled": _PIPELINE, "ingest_worker_stale": _PIPELINE,
    "db_pool_exhausted": _PIPELINE,
    "discovery_missing": _DISCOVERY, "discovery_replaced": _DISCOVERY,
    "discovery_unrecorded": _DISCOVERY,
    # --- security ----------------------------------------------------------------
    "door_held_open": (
        "A secured space is open: unauthorised access, and containment airflow is lost.",
        "Send somebody to close the door and find out who left it open.",
        15),
    # --- fire --------------------------------------------------------------------
    "fire_alarm_active": _FIRE_LIFE, "smoke_fire": _FIRE_LIFE, "gas_agent_released": _FIRE_LIFE,
    "gas_release_imminent": (
        "Extinguishing gas discharges into the room in seconds. It displaces oxygen.",
        "Leave the room now and close the door. Use the abort switch only if you are "
        "certain there is no fire, as the site procedure allows.",
        0),
    "smoke_action": (
        "Smoke is confirmed at a level that precedes a fire alarm and a gas release.",
        "Send somebody to the detector's zone to find the source. Prepare to evacuate.",
        2),
    "smoke_alert": (
        "A trace of smoke: often an overheating component well before any flame.",
        "Investigate the zone: look and smell for overheating equipment or cabling.",
        10),
    "fire_panel_trouble": _FIRE_PANEL, "fire_panel_supervisory": _FIRE_PANEL,
    "gas_agent_pressure_low": (
        "The suppression cylinders may not hold enough agent to put out a fire.",
        "Call the fire system contractor to check and recharge the cylinders.",
        240),
    # --- capacity ----------------------------------------------------------------
    "days_of_supply_low": (
        "The site will run out of the stock this tracks before the next planned delivery.",
        "Bring the next delivery forward.",
        None),
    "headroom_exhausted": (
        "No spare capacity remains; the next addition overloads the system.",
        "Stop new deployments on this system and plan capacity.",
        None),
    "pue_excursion": (
        "The site is using more energy on cooling and losses than normal for its load.",
        "Look for plant running that should be staged off, simultaneous heating and "
        "cooling, or setpoints changed by hand.",
        None),
    "redundancy_lost": (
        "The system is running without its spare: the next single failure takes it down.",
        "Restore the failed unit. Postpone maintenance on the remaining ones until then.",
        60),
    "single_corded_load": (
        "The device has one power feed; it goes down with that feed.",
        "Fit the second cord, or record the exception.",
        None),
}

#: When a type has no entry of its own: something true of its whole category.
_BY_CATEGORY: dict[str, _G] = {
    tax.COOLING: ("Cooling capacity or stability is reduced; temperatures may follow.",
                  "Check the unit named in the alarm and the others serving the same room.",
                  30),
    tax.POWER: ("A power path is degraded or lost; redundancy may be gone.",
                "Check the equipment named in the alarm and confirm the redundant path is "
                "healthy.", 15),
    tax.ENVIRONMENTAL: ("Conditions in the space are outside their limits.",
                        "Check the room's cooling and the sensor's surroundings.", 30),
    tax.IT_EQUIPMENT: ("The device is degraded; what runs on it may be affected.",
                       "Check the device's own status page and tell its owner.", 60),
    tax.NETWORK: ("Connectivity is degraded or lost on this path.",
                  "Check the link and the devices at both ends.", 30),
    tax.VISIBILITY: ("The platform cannot see part of the estate properly.",
                     "Open System Status and restore the reading path.", 60),
    tax.FIRE: _FIRE_PANEL,
    tax.SECURITY: ("A physical security condition needs checking.",
                   "Send somebody to the location.", 15),
    tax.CAPACITY: ("A capacity margin has been used up.", "Plan capacity.", None),
}


def guide_for(alarm_type: str | None, category: str | None = None) -> dict[str, Any] | None:
    """The response guidance for a condition, or None when nothing fits."""
    if not alarm_type:
        return None
    canonical = tax.canonical_alarm_type(alarm_type)
    entry = GUIDE.get(alarm_type) or GUIDE.get(canonical)
    specific = entry is not None
    if entry is None:
        entry = _BY_CATEGORY.get(category or tax.classify(alarm_type))
    if entry is None:
        return None
    consequence, action, minutes = entry
    return {
        "consequence": consequence,
        "action": action,
        "respond_within_min": minutes,
        # Written for this condition, or only for its category.
        "specific": specific,
        "reviewed": alarm_type in REVIEWED or canonical in REVIEWED,
    }
