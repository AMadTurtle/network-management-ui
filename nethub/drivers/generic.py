from . import register
from .base import Driver


@register
class Generic(Driver):
    key, vendor, label = "generic", "Generic", "Reachability only (ICMP/TCP)"
    notes = "Ping/TCP monitoring only. Use for anything without SNMP or SSH access."
    capabilities = set()


@register
class Snmp(Driver):
    key, vendor, label = "snmp", "Generic", "Generic SNMP device"
    notes = "Monitoring via SNMP v1/v2c/v3: status, uptime, interface traffic and errors."
    capabilities = {"snmp", "interfaces", "vlans", "clients", "neighbors"}
