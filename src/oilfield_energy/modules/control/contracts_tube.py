"""Compatibility exports; resource physics contracts are owned by resources.

Existing control contracts keep the same class identities and JSON schema.
New callers use the registered resources.contracts boundary.
"""

from oilfield_energy.modules.resources.contracts import TubeBox as TubeBox
from oilfield_energy.modules.resources.contracts import TubeCommand as TubeCommand
from oilfield_energy.modules.resources.contracts import TubeDeviceModel as TubeDeviceModel
from oilfield_energy.modules.resources.contracts import TubeResource as TubeResource
from oilfield_energy.modules.resources.contracts import TubeState as TubeState
from oilfield_energy.modules.resources.contracts import TubeTransition as TubeTransition
from oilfield_energy.modules.resources.contracts import TubeValue as TubeValue
