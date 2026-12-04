package com.herd.phoneagent;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.util.AtomicFile;
import android.widget.TextView;
import android.widget.Button;
import android.widget.LinearLayout;
import android.provider.Settings;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;

public final class MainActivity extends Activity implements SensorEventListener {
    private static final int MAX_EVENTS = 2048;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private SensorManager manager;
    private PowerManager.WakeLock wakeLock;
    private TextView status;
    private JSONArray events;
    private String requestId = "", action = "";
    private int sensorType, duration, dropped;
    private boolean sampling, completed;
    private Runnable timeout;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout layout = new LinearLayout(this); layout.setOrientation(LinearLayout.VERTICAL); layout.setPadding(24, 24, 24, 24);
        status = new TextView(this); layout.addView(status);
        Button settings = new Button(this); settings.setText("Open Accessibility settings"); settings.setOnClickListener(v -> startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))); layout.addView(settings); setContentView(layout);
        manager = (SensorManager) getSystemService(Context.SENSOR_SERVICE);
        if (state == null && getIntent().hasExtra("herd_action")) startRequest(getIntent());
        else if (state == null) refreshControlStatus();
        else status.setText("Previous activity was recreated; no request restarted.");
    }
    @Override protected void onNewIntent(Intent intent) { super.onNewIntent(intent); setIntent(intent); if (intent.hasExtra("herd_action")) startRequest(intent); else refreshControlStatus(); }
    private void refreshControlStatus() { status.setText("Herd Phone Agent\nAccessibility control: " + (HerdAccessibilityService.instance != null ? "enabled" : "disabled") + "\nEnable or revoke it in Accessibility settings."); }
    @Override protected void onResume() { super.onResume(); if (!getIntent().hasExtra("herd_action")) refreshControlStatus(); }
    private JSONObject base(String state) throws Exception {
        JSONObject o = new JSONObject(); o.put("request_id", requestId); o.put("action", action); o.put("status", state); return o;
    }
    private void write(JSONObject data) throws Exception {
        File dir = new File(getFilesDir(), "herd");
        if (!dir.exists() && !dir.mkdirs()) throw new java.io.IOException("Cannot create result directory");
        if (!RequestId.valid(requestId)) throw new IllegalArgumentException("Invalid request_id");
        AtomicFile file = new AtomicFile(new File(dir, requestId + ".json")); FileOutputStream out = null;
        try { out = file.startWrite(); out.write(data.toString().getBytes(StandardCharsets.UTF_8)); file.finishWrite(out); pruneResults(dir); }
        catch (Exception e) { if (out != null) file.failWrite(out); throw e; }
    }
    private void pruneResults(File dir) {
        File[] files = dir.listFiles((d, name) -> !name.equals("wifi-adb-guard.json") && name.endsWith(".json") && RequestId.valid(name.substring(0, name.length() - 5)));
        if (files == null || files.length <= 32) return;
        java.util.Arrays.sort(files, (a, b) -> Long.compare(b.lastModified(), a.lastModified()));
        int retained = 1;
        for (File file : files) {
            if (file.getName().equals(requestId + ".json")) continue;
            if (retained < 32) retained++; else file.delete();
        }
    }
    private void startRequest(Intent intent) {
        if (sampling && !completed) fail("interrupted", "Superseded by another request");
        stopSampling(); completed = false;
        requestId = intent.getStringExtra("request_id"); if (requestId == null) requestId = "";
        action = intent.getStringExtra("herd_action"); if (action == null) action = "";
        if (!RequestId.valid(requestId)) { status.setText("Invalid request_id: use 1–64 ASCII letters, digits, _ or -"); completed = true; return; }
        sensorType = intent.getIntExtra("sensor_type", Sensor.TYPE_ACCELEROMETER);
        duration = Math.max(100, Math.min(10000, intent.getIntExtra("duration_ms", 1000)));
        try {
            write(base("running"));
            if (manager == null) { fail("sensor_service_unavailable", "Sensor service unavailable"); return; }
            if ("list_sensors".equals(action)) {
                JSONArray list = new JSONArray();
                for (Sensor s : manager.getSensorList(Sensor.TYPE_ALL)) {
                    JSONObject item = new JSONObject(); item.put("name", s.getName()); item.put("type", s.getType()); item.put("vendor", s.getVendor()); item.put("resolution", s.getResolution()); item.put("range", s.getMaximumRange()); list.put(item);
                }
                JSONObject result = base("ok"); result.put("sensors", list); complete(result); return;
            }
            if (!"sample_sensor".equals(action)) { fail("invalid_action", "Expected list_sensors or sample_sensor"); return; }
            Sensor sensor = manager.getDefaultSensor(sensorType);
            if (sensor == null) { fail("sensor_unavailable", "No default sensor for requested type, or access is restricted"); return; }
            events = new JSONArray(); dropped = 0;
            PowerManager power = (PowerManager) getSystemService(Context.POWER_SERVICE);
            if (power == null) { fail("power_service_unavailable", "Power service unavailable"); return; }
            wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "HerdPhoneAgent:sample"); wakeLock.acquire(15000);
            sampling = true;
            if (!manager.registerListener(this, sensor, SensorManager.SENSOR_DELAY_NORMAL)) { fail("registration_failed", "Sensor listener registration failed or permission is required"); return; }
            status.setText("Sampling sensor " + sensorType + " for " + duration + " ms");
            timeout = () -> finishSample(); handler.postDelayed(timeout, duration);
        } catch (SecurityException e) { fail("permission_denied", e.toString()); }
          catch (Exception e) { fail("operation_failed", e.toString()); }
    }
    @Override public void onSensorChanged(SensorEvent event) {
        if (!sampling) return;
        if (events.length() >= MAX_EVENTS) { dropped++; return; }
        try {
            JSONObject row = new JSONObject(); row.put("timestamp_ns", event.timestamp); row.put("accuracy", event.accuracy);
            JSONArray values = new JSONArray(); for (float v : event.values) { if (Float.isFinite(v)) values.put((double)v); else values.put(JSONObject.NULL); }
            row.put("values", values); events.put(row);
        } catch (Exception e) { fail("sample_encoding_failed", e.toString()); }
    }
    @Override public void onAccuracyChanged(Sensor sensor, int accuracy) { }
    private void finishSample() {
        if (!sampling || completed) return;
        try { JSONObject result = base("ok"); result.put("sensor_type", sensorType); result.put("duration_ms", duration); result.put("events", events); result.put("dropped_events", dropped); complete(result); }
        catch (Exception e) { fail("operation_failed", e.toString()); }
    }
    private void complete(JSONObject result) throws Exception { stopSampling(); write(result); completed = true; status.setText("Request complete: " + requestId); }
    private void fail(String code, String message) {
        stopSampling();
        try { JSONObject result = base("error"); result.put("error_code", code); result.put("message", message); write(result); completed = true; status.setText("Request failed: " + code); }
        catch (Exception e) { status.setText("Result write failed: " + e); }
    }
    private void stopSampling() {
        sampling = false;
        if (timeout != null) { handler.removeCallbacks(timeout); timeout = null; }
        if (manager != null) manager.unregisterListener(this);
        if (wakeLock != null) { if (wakeLock.isHeld()) wakeLock.release(); wakeLock = null; }
    }
    @Override protected void onDestroy() { if (sampling && !completed) fail("interrupted", "Activity destroyed before sample finished"); stopSampling(); super.onDestroy(); }
}






