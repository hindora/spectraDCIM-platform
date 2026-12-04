"""Alarm or alert is decided per condition, not by its severity.

An alarm needs a response now; an alert needs attention, not now. The class
followed severity, so a warm rack was an alert when this platform read it and an
alarm when the sensor sent the trap (the vendor calls it Major), one dead power
supply was an alarm and a trace of smoke was not. The list below was reviewed
condition by condition and approved on 2026-12-04
(docs/42-alarm-or-alert-review.md).

One table, read by every path that raises an alarm. A row may name a point
(`instance`) or a kind of device; the most specific one wins. A condition with
no row still follows its severity.

Severity follows the class: an alert is at most Minor, an alarm at least Major.
Alarms already over keep what they were raised with.

Revision ID: 0147
Revises: 0146
"""

from __future__ import annotations

from alembic import op

revision = "0147"
down_revision = "0146"
branch_labels = None
depends_on = None

ALERT = (
    "ambient_temp_high", "pdu_temp_high", "sensor_mid_temp_high", "sensor_outlet_temp_high",
    "humidity_high", "pdu_humidity_high", "humidity_low", "sensor_high_airflow",
    "battery_temp_high", "battery_low_health", "cpu_high", "memory_high", "psu_failure",
    "pdu_load_high", "bulk_fuel_low", "makeup_water_low", "power_factor_low",
    "phase_imbalance", "collector_duplicate", "auth_failure",
)
ALARM = ("smoke_alert", "ats_not_in_auto", "generator_fuel_loss", "door_held_open",
         "server_power_off")
ALARM_POINTS = ("Alarm_HighCHWSupply", "Alarm_CondPressLimit", "Alarm_Transfer")
#: One of these going quiet is a ticket. `sensor` is one mounted in a rack: the
#: free-standing instruments (smoke, fuel, hydrogen, chilled water) are
#: `instrument`, and losing one of those is losing sight of a hazard.
QUIET_IS_AN_ALERT = ("server", "sensor", "pdu")

ROWS = ([(t, "", "", "alert") for t in ALERT]
        + [(t, "", "", "alarm") for t in ALARM]
        + [("equipment_alarm", p, "", "alarm") for p in ALARM_POINTS]
        + [("endpoint_unreachable", "", d, "alert") for d in QUIET_IS_AN_ALERT])


def _in(names: tuple[str, ...]) -> str:
    return ", ".join(f"'{n}'" for n in names)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE alarm_class (
            alarm_type     text NOT NULL,
            instance       text NOT NULL DEFAULT '',
            device_type    text NOT NULL DEFAULT '',
            response_class text NOT NULL CHECK (response_class IN ('alarm', 'alert')),
            edited_by      text,
            edited_at      timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (alarm_type, instance, device_type)
        )""")
    op.execute("INSERT INTO alarm_class (alarm_type, instance, device_type, response_class) "
               "VALUES " + ", ".join(str(r) for r in ROWS))
    op.execute(f"""UPDATE alarm_rule SET severity = 'MINOR'
                    WHERE alarm_type IN ({_in(ALERT)})
                      AND severity::text IN ('CRITICAL', 'MAJOR')""")
    op.execute(f"""UPDATE alarm_rule SET severity = 'MAJOR'
                    WHERE alarm_type IN ({_in(ALARM)})
                      AND severity::text NOT IN ('CRITICAL', 'MAJOR')""")
    # The limit behind `pdu_temp_high`. It existed only as the PDU's own trap,
    # and a trap that is lost is never sent again.
    op.execute("""
        INSERT INTO alarm_rule (name, alarm_type, enabled, device_types, metric_key,
            metric_kind, operator, threshold, clear_threshold, dwell_samples,
            clear_dwell_samples, severity, message_tpl, detection, category)
        VALUES ('pdu-intake-temp-critical', 'ambient_temp_critical', true,
            ARRAY['pdu', 'floor_pdu'], 'ambient_temperature', 'numeric', '>', 38, 35, 2, 2,
            'CRITICAL', 'Rack air at the PDU {value} C above {threshold} C', 'threshold',
            'environmental')""")


def downgrade() -> None:
    op.execute("DELETE FROM alarm_rule WHERE name = 'pdu-intake-temp-critical'")
    # What each was before: read from the rules as they stood at 0146.
    op.execute("""UPDATE alarm_rule SET severity = 'MAJOR'
                   WHERE severity = 'MINOR' AND alarm_type IN ('pdu_temp_high',
                     'pdu_humidity_high', 'battery_temp_high', 'psu_failure',
                     'pdu_load_high', 'bulk_fuel_low', 'makeup_water_low',
                     'power_factor_low', 'phase_imbalance')""")
    op.execute("""UPDATE alarm_rule SET severity = 'MINOR'
                   WHERE severity = 'MAJOR' AND alarm_type IN ('smoke_alert',
                     'ats_not_in_auto', 'door_held_open')""")
    op.execute("DROP TABLE alarm_class")
