package com.herd.phoneagent;

import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.net.*;
import android.os.*;
import android.provider.Settings;
import android.util.AtomicFile;
import org.json.JSONObject;
import java.io.*;
import java.net.Inet4Address;
import java.nio.charset.StandardCharsets;

public final class WifiAdbGuard extends Service {
    public static final String ENABLE = "com.herd.phoneagent.guard.ENABLE";
    public static final String DISABLE = "com.herd.phoneagent.guard.DISABLE";
    public static final String RESUME = "com.herd.phoneagent.guard.RESUME";
    private static final String KEY = "adb_wifi_enabled";
    private ConnectivityManager connectivity;
    private ConnectivityManager.NetworkCallback callback;
    private SharedPreferences prefs;
    private volatile boolean halted;
    private boolean evaluationQueued;
    private final Object evaluationLock = new Object();
    private final Handler handler = new Handler(Looper.getMainLooper());
    private static final long OBSERVATION_INTERVAL_MS = 45000L;
    private final Runnable periodicEvaluation = new Runnable() {
        @Override public void run() {
            scheduleEvaluate();
            if (!halted && prefs != null && prefs.getBoolean("enabled", false)) handler.postDelayed(this, OBSERVATION_INTERVAL_MS);
        }
    };

    @Override public void onCreate() {
        super.onCreate(); prefs = getSharedPreferences("wifi_guard", 0);
        connectivity = (ConnectivityManager)getSystemService(CONNECTIVITY_SERVICE);
        if (Build.VERSION.SDK_INT >= 26) ((NotificationManager)getSystemService(NOTIFICATION_SERVICE)).createNotificationChannel(new NotificationChannel("wifi_guard", "Wireless ADB guard", NotificationManager.IMPORTANCE_LOW));
        Intent stop = new Intent(this, WifiAdbGuard.class).setAction(DISABLE);
        PendingIntent stopIntent = PendingIntent.getService(this, 1, stop, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder b = Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(this, "wifi_guard") : new Notification.Builder(this);
        Notification n = b.setSmallIcon(android.R.drawable.stat_sys_warning).setContentTitle("Wireless ADB guard active").setContentText("Monitoring Wi-Fi for wireless debugging").setOngoing(true).addAction(new Notification.Action.Builder(null, "Stop", stopIntent).build()).build();
        startForeground(701, n);
    }
    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? RESUME : intent.getAction();
        if (DISABLE.equals(action)) {
            halted = true;
            handler.removeCallbacksAndMessages(null);
            boolean saved = prefs.edit().putBoolean("enabled", false).commit();
            if (saved) writeStatus(this, "disabled", false, false, "");
            else {
                writeStatus(this, "storage_error", false, false, "disable_commit_failed_may_restart_after_boot");
                try { Notification.Builder failure = Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(this, "wifi_guard") : new Notification.Builder(this);
                ((NotificationManager)getSystemService(NOTIFICATION_SERVICE)).notify(702, failure.setSmallIcon(android.R.drawable.stat_notify_error).setContentTitle("Wireless ADB guard: stop not saved").setContentText("Guard stopped now; it may restart after reboot").setAutoCancel(true).build()); } catch (RuntimeException e) { android.util.Log.e("WifiAdbGuard", "Could not display stop failure", e); }
            }
            stopSelf(); return START_NOT_STICKY;
        }
        if (ENABLE.equals(action)) {
            halted = false;
            if (!prefs.edit().putBoolean("enabled", true).remove("network_handle").remove("retry_count").remove("last_attempt_ms").remove("healthy_since_ms").remove("boot").commit()) {
                writeStatus(this, "storage_error", false, false, "preference_commit_failed"); stopSelf(); return START_NOT_STICKY;
            }
        } else if (!GuardPolicy.shouldResume(RESUME.equals(action), prefs.getBoolean("enabled", false))) { stopSelf(); return START_NOT_STICKY; }
        else halted = false;
        if (Build.VERSION.SDK_INT < 30) { writeStatus(this, "unsupported", false, false, "requires_android_11"); stopSelf(); return START_NOT_STICKY; }
        if (connectivity == null) { writeStatus(this, "error", false, false, "connectivity_unavailable"); stopSelf(); return START_NOT_STICKY; }
        if (callback == null) {
            callback = new ConnectivityManager.NetworkCallback() {
                @Override public void onAvailable(Network n) { scheduleEvaluate(); }
                @Override public void onCapabilitiesChanged(Network n, NetworkCapabilities c) { scheduleEvaluate(); }
                @Override public void onLinkPropertiesChanged(Network n, LinkProperties p) { scheduleEvaluate(); }
                @Override public void onLost(Network n) { scheduleEvaluate(); }
            };
            try { connectivity.registerNetworkCallback(new NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build(), callback); }
            catch (RuntimeException e) { callback = null; writeStatus(this, "error", false, false, e.getClass().getSimpleName()); stopSelf(); return START_NOT_STICKY; }
        }
        scheduleEvaluate();
        handler.removeCallbacks(periodicEvaluation);
        handler.postDelayed(periodicEvaluation, OBSERVATION_INTERVAL_MS);
        return START_STICKY;
    }
    private void scheduleEvaluate() {
        synchronized (evaluationLock) {
            if (halted || evaluationQueued) return;
            evaluationQueued = true;
        }
        handler.post(() -> {
            synchronized (evaluationLock) { evaluationQueued = false; }
            evaluate();
        });
    }
    private void evaluate() {
        if (halted || !prefs.getBoolean("enabled", false)) return;
        boolean permission = checkSelfPermission("android.permission.WRITE_SECURE_SETTINGS") == PackageManager.PERMISSION_GRANTED;
        try {
            int boot = Settings.Global.getInt(getContentResolver(), Settings.Global.BOOT_COUNT, -1);
            if (boot < 0) { writeStatus(this, "error", false, false, "boot_count_unavailable"); return; }
            if (GuardPolicy.bootChanged(prefs.getInt("boot", -1), boot) && !prefs.edit().putInt("boot", boot).remove("network_handle").remove("retry_count").remove("last_attempt_ms").remove("healthy_since_ms").commit()) { writeStatus(this, "storage_error", false, false, "boot_commit_failed"); return; }
            Network selected = null;
            for (Network n : connectivity.getAllNetworks()) {
                NetworkCapabilities c = connectivity.getNetworkCapabilities(n); LinkProperties p = connectivity.getLinkProperties(n);
                if (c == null || !c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || c.hasTransport(NetworkCapabilities.TRANSPORT_VPN) || p == null) continue;
                for (LinkAddress a : p.getLinkAddresses()) if (a.getAddress() instanceof Inet4Address && !a.getAddress().isLoopbackAddress() && !a.getAddress().isLinkLocalAddress()) { selected = n; break; }
                if (selected != null) break;
            }
            boolean on = Settings.Global.getInt(getContentResolver(), KEY, 0) == 1;
            String handle = selected == null ? "" : Long.toString(selected.getNetworkHandle());
            long now = SystemClock.elapsedRealtime();
            boolean wifiReady = selected != null;
            boolean sameNetwork = wifiReady && handle.equals(prefs.getString("network_handle", ""));
            if (wifiReady && !sameNetwork && !prefs.edit().putString("network_handle", handle).putInt("retry_count", 0).remove("last_attempt_ms").remove("healthy_since_ms").commit()) { writeStatus(this, "storage_error", true, on, "network_commit_failed"); return; }
            if ((!wifiReady || !on) && prefs.contains("healthy_since_ms") && !prefs.edit().remove("healthy_since_ms").commit()) { writeStatus(this, "storage_error", wifiReady, on, "health_commit_failed"); return; }
            int retries = wifiReady ? prefs.getInt("retry_count", 0) : 0;
            long lastAttempt = wifiReady ? prefs.getLong("last_attempt_ms", 0L) : 0L;
            if (on && wifiReady) {
                long healthySince = prefs.getLong("healthy_since_ms", 0L);
                if (healthySince == 0L && !prefs.edit().putLong("healthy_since_ms", now).commit()) { writeStatus(this, "storage_error", true, true, "health_commit_failed"); return; }
                if (healthySince != 0L && GuardPolicy.stableOnResetsBudget(Math.max(0L, now - healthySince)) && retries > 0 && !prefs.edit().putInt("retry_count", 0).remove("last_attempt_ms").commit()) { writeStatus(this, "storage_error", true, true, "retry_reset_commit_failed"); return; }
            }
            String decision = GuardPolicy.decide(Build.VERSION.SDK_INT, permission, selected != null, on, retries, lastAttempt == 0L ? Long.MAX_VALUE : Math.max(0L, now - lastAttempt));
            if ("cooldown_elapsed".equals(decision)) {
                if (!prefs.edit().putInt("retry_count", 0).remove("last_attempt_ms").commit()) { writeStatus(this, "storage_error", true, false, "cooldown_commit_failed"); return; }
                retries = 0;
                decision = "attempt";
            }
            if (!"attempt".equals(decision)) { writeStatus(this, decision, selected != null, on, ""); return; }
            if (!prefs.edit().putString("network_handle", handle).putInt("retry_count", retries + 1).putLong("last_attempt_ms", now).commit()) { writeStatus(this, "storage_error", true, on, "attempt_commit_failed"); return; }
            boolean accepted = Settings.Global.putInt(getContentResolver(), KEY, 1);
            boolean observed = Settings.Global.getInt(getContentResolver(), KEY, 0) == 1;
            writeStatus(this, accepted ? "requested" : "write_rejected", true, observed, accepted ? "" : "setting_write_rejected");
        } catch (SecurityException e) { writeStatus(this, "permission_denied", false, false, e.getClass().getSimpleName()); }
          catch (RuntimeException e) { writeStatus(this, "error", false, false, e.getClass().getSimpleName()); }
    }
    static void writeStatus(Context context, String state, boolean wifi, boolean on, String error) {
        try {
            File dir = new File(context.getFilesDir(), "herd"); if (!dir.exists() && !dir.mkdirs()) return;
            JSONObject data = new JSONObject(); data.put("state", state); data.put("guard_enabled", context.getSharedPreferences("wifi_guard", 0).getBoolean("enabled", false)); data.put("wifi_ready", wifi); data.put("adb_wifi_setting_on", on); data.put("time_ms", System.currentTimeMillis()); data.put("error", error);
            AtomicFile f = new AtomicFile(new File(dir, "wifi-adb-guard.json")); FileOutputStream out = f.startWrite();
            try { out.write(data.toString().getBytes(StandardCharsets.UTF_8)); f.finishWrite(out); } catch (Exception e) { f.failWrite(out); }
        } catch (Exception ignored) { android.util.Log.e("WifiAdbGuard", "Could not write status"); }
    }
    @Override public void onDestroy() { halted = true; handler.removeCallbacksAndMessages(null); if (callback != null && connectivity != null) { try { connectivity.unregisterNetworkCallback(callback); } catch (RuntimeException ignored) { } callback = null; } super.onDestroy(); }
    @Override public IBinder onBind(Intent intent) { return null; }
}


