"""
AgentCarDiag Automotive Simulators Package.
Strictly isolated from physical VCI/Oscilloscope drivers.
Every simulated response is tagged `is_simulated=True` and NEVER classified as physical evidence.
"""

from app.simulators.automotive_simulator import (
    SimulatedECU,
    SimulatedVehicle,
    SimulatedVCIAdapter,
    SimulatedOscilloscope,
    create_preset_vehicle,
)

__all__ = [
    "SimulatedECU",
    "SimulatedVehicle",
    "SimulatedVCIAdapter",
    "SimulatedOscilloscope",
    "create_preset_vehicle",
]
