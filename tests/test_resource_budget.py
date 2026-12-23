import threading
import unittest
from types import SimpleNamespace

from src.services.resource_budget import ResourceBudget, ResourceCancelled, processor_resources
from src.services.processing_plan import compile_plan


class ResourceBudgetTests(unittest.TestCase):
    def test_cpu_preview_reservation_and_independent_io(self):
        budget = ResourceBudget(cpu=2)
        cpu = budget.try_acquire({"cpu"})
        self.assertIsNone(budget.try_acquire({"cpu"}))
        preview = budget.acquire_preview({"cpu"}, lambda: False)
        io = budget.try_acquire({"io"})
        self.assertIsNotNone(io)
        for lease in (cpu, preview, io):
            lease.release()
            lease.release()
        self.assertTrue(all(value == 0 for value in budget.active.values()))

    def test_gpu_preview_waiting_has_priority_and_cancels(self):
        budget = ResourceBudget()
        current = budget.try_acquire({"gpu"})
        started, cancelled, finished = threading.Event(), threading.Event(), threading.Event()
        errors = []
        def cancel_check():
            started.set()
            return cancelled.is_set()
        def wait():
            try:
                lease = budget.acquire_preview({"gpu"}, cancel_check)
                lease.release()
            except ResourceCancelled:
                errors.append("cancelled")
            finally:
                finished.set()
        worker = threading.Thread(target=wait)
        worker.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertEqual(budget.waiting_preview["gpu"], 1)
            self.assertIsNone(budget.try_acquire({"gpu"}))
            cancelled.set()
            self.assertTrue(finished.wait(2))
            self.assertEqual(errors, ["cancelled"])
            self.assertEqual(budget.waiting_preview["gpu"], 0)
        finally:
            cancelled.set()
            current.release()
            worker.join(2)

    def test_resource_classes_follow_processing_plan(self):
        for op, params, expected in (("remux", {}, {"io"}), ("set_default_tracks", {}, {"io"}),
                                     ("transcode", {"codec": "libx265"}, {"cpu"}),
                                     ("denoise", {"algo": "nlmeans_opencl", "codec": "libx265"}, {"cpu", "gpu"})):
            self.assertEqual(processor_resources(SimpleNamespace(processing_plan=compile_plan(op, params))), expected)

    def test_reservations_are_atomic(self):
        budget = ResourceBudget()
        gpu = budget.try_acquire({"gpu"})
        self.assertIsNone(budget.try_acquire({"cpu", "gpu"}))
        self.assertEqual(budget.active["cpu"], 0)
        gpu.release()
        lease = budget.try_acquire({"cpu", "gpu"})
        self.assertIsNotNone(lease)
        lease.release()
