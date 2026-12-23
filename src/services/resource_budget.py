"""Film-local, non-preemptive CPU/GPU/I/O admission with preview priority."""
from collections import Counter
from threading import Condition


class ResourceCancelled(RuntimeError):
    pass


class Reservation:
    def __init__(self, budget, resources, preview):
        self.budget, self.resources, self.preview = budget, resources, preview
        self.released = False

    def release(self):
        with self.budget.condition:
            if not self.released:
                self.released = True
                self.budget.active.subtract(self.resources)
                if not self.preview:
                    self.budget.exports.subtract(self.resources)
                self.budget.condition.notify_all()


class ResourceBudget:
    def __init__(self, cpu=2):
        self.condition = Condition()
        self.capacity = {"cpu": max(1, cpu), "gpu": 1, "io": 2}
        self.active = Counter()
        self.exports = Counter()
        self.waiting_preview = Counter()

    def set_cpu_capacity(self, count):
        with self.condition:
            self.capacity["cpu"] = max(1, count)
            self.condition.notify_all()

    def try_acquire(self, resources, *, preview=False):
        resources = frozenset(resources)
        with self.condition:
            for kind in resources:
                if self.active[kind] >= self.capacity[kind]:
                    return None
                if not preview and self.waiting_preview[kind]:
                    return None
                if kind == "cpu" and not preview and self.exports[kind] >= max(1, self.capacity[kind] - 1):
                    return None
            self.active.update(resources)
            if not preview:
                self.exports.update(resources)
            return Reservation(self, resources, preview)

    def acquire_preview(self, resources, cancel_cb):
        resources = frozenset(resources)
        with self.condition:
            self.waiting_preview.update(resources)
            try:
                while True:
                    if cancel_cb():
                        raise ResourceCancelled("Preview cancelled while waiting for resources")
                    lease = self.try_acquire(resources, preview=True)
                    if lease is not None:
                        return lease
                    self.condition.wait(0.05)
            finally:
                self.waiting_preview.subtract(resources)
                self.condition.notify_all()


def picture_resources(params):
    resources = {"cpu"}
    if "nvenc" in params.get("codec", "hevc_nvenc") or params.get("algo") in {"nlmeans_opencl", "vbm3d", "knlm_cl"}:
        resources.add("gpu")
    return resources


def processor_resources(processor):
    plan = getattr(processor, "processing_plan", None)
    if plan is None:
        return set()
    return picture_resources(plan.parameters()) if plan.reencode else {"io"}


RESOURCE_BUDGET = ResourceBudget()
