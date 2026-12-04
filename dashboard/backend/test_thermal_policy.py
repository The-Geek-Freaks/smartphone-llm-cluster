from datetime import datetime, timedelta, timezone
import unittest

import thermal_policy as policy


# Exact non-sensitive structure and values from Phone09's 2026-12-03
# read-only `dumpsys hardware_properties` capture.
PHONE09_DUMP = """****** Dump of HardwarePropertiesManagerService ******
CPU temperatures: [26.7]
CPU throttling temperatures: [85.0]
CPU shutdown temperatures: [117.0]
CPU vr throttling temperatures: [85.0]
GPU temperatures: [26.7]
GPU throttling temperatures: [85.0]
GPU shutdown temperatures: [117.0]
GPU vr throttling temperatures: [85.0]
Battery temperatures: [25.0]
Battery throttling temperatures: [50.0]
Battery shutdown temperatures: [60.0]
Battery vr throttling temperatures: [50.0]
Skin temperatures: [25.0]
Skin throttling temperatures: [50.0]
Skin shutdown temperatures: [90.0]
Skin vr throttling temperatures: [50.0]
Fan speed: []
"""
NOW = datetime(2026, 12, 3, 19, 0, tzinfo=timezone.utc)
STAMP = "2026-12-03T18:59:30Z"
LG_DUMP = """CPU temperatures: [28.3, 28.0]
CPU throttling temperatures: [85.0, 85.0]
CPU shutdown temperatures: [115.0, 115.0]
Battery temperatures: [24.7]
Battery throttling temperatures: [-3.4028235E38]
Battery shutdown temperatures: [60.0]
Skin temperatures: [25.4]
Skin throttling temperatures: [44.0]
Skin shutdown temperatures: [70.0]
"""


class LegacyThermalPolicyTests(unittest.TestCase):
    def observe(self, raw=PHONE09_DUMP, **kwargs):
        return policy.observe_legacy_worker_thermal(
            api_level=kwargs.pop("api_level", 28), hardware_properties=raw,
            observed_at=kwargs.pop("observed_at", STAMP), now=kwargs.pop("now", NOW), **kwargs)

    def test_actual_phone09_capture_is_worker_safe_without_thermal_status(self):
        result = self.observe()
        self.assertTrue(result.admission_allowed)
        self.assertIsNone(result.thermal_status)
        self.assertEqual(result.source, "adb:dumpsys hardware_properties")
        self.assertEqual(result.sensors["CPU"].current_c, (26.7,))
        self.assertEqual(result.sensors["CPU"].throttle_c, (85.0,))
        self.assertEqual(result.sensors["Battery"].shutdown_c, (60.0,))
        self.assertEqual(result.reason, "legacy_worker_safe")

    def test_current_sdk_does_not_use_legacy_fallback(self):
        result = self.observe(api_level=35)
        self.assertFalse(result.admission_allowed)
        self.assertIsNone(result.thermal_status)
        self.assertEqual(result.reason, "api_not_legacy")

    def test_threshold_guard_holds_without_reclassifying_status(self):
        raw = PHONE09_DUMP.replace("CPU temperatures: [26.7]", "CPU temperatures: [75.0]")
        result = self.observe(raw)
        self.assertFalse(result.admission_allowed)
        self.assertIsNone(result.thermal_status)
        self.assertEqual(result.reason, "cpu_within_guard_margin")

    def test_battery_and_skin_vendor_thresholds_are_independent_holds(self):
        battery = self.observe(PHONE09_DUMP.replace("Battery temperatures: [25.0]", "Battery temperatures: [40.0]"))
        skin = self.observe(PHONE09_DUMP.replace("Skin temperatures: [25.0]", "Skin temperatures: [40.0]"))
        self.assertEqual(battery.reason, "battery_within_guard_margin")
        self.assertEqual(skin.reason, "skin_within_guard_margin")

    def test_invalid_missing_or_nonfinite_vectors_hold(self):
        for raw in (
            PHONE09_DUMP.replace("CPU shutdown temperatures: [117.0]", ""),
            PHONE09_DUMP.replace("CPU throttling temperatures: [85.0]", "CPU throttling temperatures: [85.0, 84.0]"),
            PHONE09_DUMP.replace("CPU temperatures: [26.7]", "CPU temperatures: [-41.0]"),
            PHONE09_DUMP.replace("CPU temperatures: [26.7]", "CPU temperatures: [nan]"),
        ):
            result = self.observe(raw)
            self.assertFalse(result.admission_allowed)
            self.assertIsNone(result.thermal_status)
            self.assertIn(result.reason, {"incomplete_or_invalid_vendor_snapshot", "cpu_within_guard_margin"})

    def test_stale_or_future_timestamps_hold(self):
        stale = self.observe(observed_at=(NOW - timedelta(seconds=121)).isoformat().replace("+00:00", "Z"))
        future = self.observe(observed_at=(NOW + timedelta(seconds=1)).isoformat().replace("+00:00", "Z"))
        self.assertEqual(stale.reason, "stale_or_invalid_timestamp")
        self.assertEqual(future.reason, "stale_or_invalid_timestamp")
        self.assertFalse(stale.admission_allowed)
        self.assertFalse(future.admission_allowed)

    def test_positive_guard_margin_is_required(self):
        for margin in (0, -1, float("nan")):
            result = self.observe(guard_margin_c=margin)
            self.assertFalse(result.admission_allowed)
            self.assertEqual(result.reason, "invalid_guard_margin")

    def test_public_payload_revalidates_vectors_not_just_boolean(self):
        result = self.observe()
        payload = policy.public_observation(result)
        self.assertTrue(policy.public_observation_is_admissible(payload, NOW))
        payload['sensors']['CPU']['current_c']=[75.0]
        self.assertFalse(policy.public_observation_is_admissible(payload, NOW))
    def test_lg_optin_accepts_only_exact_undefined_battery_shape(self):
        base=dict(api_level=28,hardware_properties=LG_DUMP,observed_at=STAMP,now=NOW,allow_lg_h930_undefined_battery_throttle=True,device_model='LG-H930')
        result=policy.observe_legacy_worker_thermal(**base)
        self.assertTrue(result.admission_allowed); self.assertEqual(result.reason,'legacy_lg_h930_cpu_worker_safe')
        self.assertIsNone(policy.public_observation(result)['sensors']['Battery']['throttle_c'])
        self.assertEqual(policy.public_observation(result)['local_battery_ceiling_c'],35.0)
        self.assertTrue(policy.public_observation_is_admissible(policy.public_observation(result),NOW))
        forged=policy.public_observation(result); forged['device_model']='Other'
        self.assertFalse(policy.public_observation_is_admissible(forged,NOW))
        forged=policy.public_observation(result); forged.pop('device_model')
        self.assertFalse(policy.public_observation_is_admissible(forged,NOW))
        for raw,model in ((LG_DUMP,'Other'),(LG_DUMP.replace('-3.4028235E38','-1.0'),'LG-H930'),(LG_DUMP.replace('Battery temperatures: [24.7]','Battery temperatures: [35.1]'),'LG-H930'),(LG_DUMP.replace('Battery shutdown temperatures: [60.0]','Battery shutdown temperatures: [34.0]'),'LG-H930'),(LG_DUMP.replace('Skin throttling temperatures: [44.0]','Skin throttling temperatures: [30.0]'),'LG-H930')):
            self.assertFalse(policy.observe_legacy_worker_thermal(**dict(base,hardware_properties=raw,device_model=model)).admission_allowed)
        for kwargs in ({'api_level':27},{'api_level':29},{'guard_margin_c':9},{'hardware_properties':LG_DUMP+'CPU temperatures: [28.0]\n'},{'hardware_properties':LG_DUMP+'Battery temperatures: [24.0]\n'},{'hardware_properties':LG_DUMP.replace('Skin temperatures: [25.4]','Skin temperatures: [nan]')},{'hardware_properties':'x'*65537}):
            self.assertFalse(policy.observe_legacy_worker_thermal(**dict(base,**kwargs)).admission_allowed)


if __name__ == "__main__":
    unittest.main()
