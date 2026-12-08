"""Owner-scoped application service for a future Web adapter and the local CLI."""

from .backup import export_save, restore_save
from .context import public_view
from .definitions import checksum
from .world import TASK_ROUTES


class AdminService:
    def __init__(self, store, owner, profiles=None):
        self.store = store
        self.owner = owner
        self.profiles = profiles or {"models": {}}

    def status(self, world):
        replay = self.store.load(self.owner, world)
        return self.describe(world, replay)

    def describe(self, world, replay):
        manifest = replay.locked["mod"]["manifest"]
        return {
            "world": world, "mod": manifest["mod_id"], "mod_version": manifest["version"],
            "definition_hash": checksum(replay.locked), "mod_hash": checksum(replay.locked["mod"]),
            "version": replay.state["version"], "routes": replay.state["routes"], **public_view(replay),
        }

    def list_worlds(self):
        return [self.status(world) for world in self.store.list(self.owner)]

    def create(self, world, locked):
        return self.describe(world, self.store.create(self.owner, world, locked))

    def available_profiles(self):
        return {key: {field: entry[field] for field in ("model_id", "capabilities", "max_output", "currency",
                                                        "price_date", "tiers")}
                for key, entry in self.profiles["models"].items()}

    def assign_routes(self, world, command, version, routes):
        if type(routes) is not dict or routes.keys() - TASK_ROUTES or any(
                type(v) is not str or v not in self.profiles["models"] for v in routes.values()):
            raise ValueError("路由需要已配置的模型 profile")
        return self.store.apply(self.owner, world, command, version, {"op": "routes", "routes": routes})

    def lifecycle(self, world, command, version, status):
        return self.store.apply(self.owner, world, command, version, {"op": "lifecycle", "status": status})

    def advance(self, world, command, version, minutes):
        return self.store.apply(self.owner, world, command, version, {"op": "advance", "minutes": minutes})

    def export(self, world, destination):
        return export_save(self.store, self.owner, world, destination)

    def restore(self, world, source):
        return self.describe(world, restore_save(self.store, self.owner, world, source))
