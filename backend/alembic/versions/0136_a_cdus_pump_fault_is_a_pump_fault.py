"""A CDU's pump fault and low flow are alarms.

0057 gave the plant's polled points their own rules and CLAIMED those points
from the generic equipment_alarm rule, so that one condition is one alarm. It
reasoned that a CDU's points with no trap of their own fall to the generic
rule - true for Alarm_Leak and Alarm_HighSupplyTemp. But Alarm_PumpFault and
Alarm_LowFlow are claimed by pump-fault-polled and pump-low-flow-polled, and
those apply to pumps only. A CDU's pump fault therefore matched nothing: in
the mixed-device test of 2026-11-26 a CDU lost two thirds of its coolant flow,
its supply rose from 32 to 37 C, the collector read Alarm_PumpFault = true,
and no alarm was raised.

A CDU's pump is a pump. The two rules now cover cdu as well, under the same
names, so the correlator treats a CDU pump fault as the cooling loss it is
for the servers on its loop.

Revision ID: 0136
Revises: 0135
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0136"
down_revision = "0135"
branch_labels = None
depends_on = None

RULES = ("pump-fault-polled", "pump-low-flow-polled")


def upgrade() -> None:
    bind = op.get_bind()
    for name in RULES:
        bind.execute(sa.text(
            "UPDATE alarm_rule SET device_types = array_append(device_types, 'cdu') "
            "WHERE name = :name AND NOT ('cdu' = ANY(device_types))"), {"name": name})


def downgrade() -> None:
    bind = op.get_bind()
    for name in RULES:
        bind.execute(sa.text(
            "UPDATE alarm_rule SET device_types = array_remove(device_types, 'cdu') "
            "WHERE name = :name"), {"name": name})
