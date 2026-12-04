package com.herd.phoneagent;

import android.Manifest;
import android.app.*;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothManager;
import android.bluetooth.le.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.location.LocationManager;
import android.os.*;
import android.util.AtomicFile;
import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.List;
import java.util.UUID;

/**
 * BLE life sign: one foreground service, two independent roles (sender = advertiser, listener = scanner).
 * Advertising and scanning only; no GATT, no connections, no commands. See BLE-HEARTBEAT.md.
 */
public final class BleHeartbeatService extends Service {
    public static final String SEND_ON = "com.herd.phoneagent.ble.SEND_ON";
    public static final String SEND_OFF = "com.herd.phoneagent.ble.SEND_OFF";
    public static final String LISTEN_ON = "com.herd.phoneagent.ble.LISTEN_ON";
    public static final String LISTEN_OFF = "com.herd.phoneagent.ble.LISTEN_OFF";
    public static final String STOP = "com.herd.phoneagent.ble.STOP";
    public static final String RESUME = "com.herd.phoneagent.ble.RESUME";
    static final String PREFS = "ble_heartbeat";
    private static final String TAG = "BleHeartbeat";
    private static final long TICK_MS = 10000L;
    private static final long SCAN_RESTART_MS = 10L * 60L * 1000L;
    private static final long SIGHTINGS_MIN_WRITE_MS = 2000L;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final ParcelUuidHolder uuid = new ParcelUuidHolder();
    private final BleState state = new BleState();
    private final SightingTable table = new SightingTable(64);
    private SharedPreferences prefs;
    private BluetoothAdapter adapter;
    private BluetoothLeAdvertiser advertiser;
    private AdvertiseCallback advCallback;
    private BluetoothLeScanner scanner;
    private ScanCallback scanCallback;
    private PowerManager.WakeLock wakeLock;
    private boolean receiverRegistered;
    private boolean sendWanted, listenWanted, stopping;
    private int counter;
    private long rejected;
    private long lastScanStartMs, lastSightingsWriteMs;
    private long lastBtEnableMs = BleHeartbeat.BT_ENABLE_NEVER;
    private boolean sightingsDirty;

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            if (stopping) return;
            try { onTick(); } catch (RuntimeException e) { fail("tick_" + e.getClass().getSimpleName(), true); }
            handler.postDelayed(this, TICK_MS);
        }
    };

    private final BroadcastReceiver btReceiver = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent i) {
            if (stopping || !BluetoothAdapter.ACTION_STATE_CHANGED.equals(i.getAction())) return;
            int s = i.getIntExtra(BluetoothAdapter.EXTRA_STATE, BluetoothAdapter.ERROR);
            if (s == BluetoothAdapter.STATE_ON) { handler.post(() -> { if (!stopping) applyDevices(); }); }
            else if (s == BluetoothAdapter.STATE_OFF || s == BluetoothAdapter.STATE_TURNING_OFF) {
                advertiser = null; scanner = null; advCallback = null; scanCallback = null;
                state.setSending(false); state.setListening(false);
                if (sendWanted) state.setSendError("bluetooth_off");
                if (listenWanted) state.setListenError("bluetooth_off");
                writeState();
            }
        }
    };

    @Override public void onCreate() {
        super.onCreate();
        prefs = getSharedPreferences(PREFS, 0);
        BluetoothManager bm = (BluetoothManager) getSystemService(BLUETOOTH_SERVICE);
        adapter = bm == null ? null : bm.getAdapter();
        if (Build.VERSION.SDK_INT >= 26) ((NotificationManager) getSystemService(NOTIFICATION_SERVICE)).createNotificationChannel(new NotificationChannel("ble_heartbeat", "BLE heartbeat", NotificationManager.IMPORTANCE_LOW));
        PendingIntent stopIntent = PendingIntent.getService(this, 2, new Intent(this, BleHeartbeatService.class).setAction(STOP), PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder b = Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(this, "ble_heartbeat") : new Notification.Builder(this);
        Notification n = b.setSmallIcon(android.R.drawable.stat_sys_data_bluetooth).setContentTitle("BLE heartbeat active").setContentText("Advertising and/or scanning for the cluster life sign").setOngoing(true).addAction(new Notification.Action.Builder(null, "Stop", stopIntent).build()).build();
        startForeground(711, n);
        state.setServiceRunning(true);
        state.setSdk(Build.VERSION.SDK_INT);
        counter = new java.util.Random().nextInt(65536);
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? RESUME : intent.getAction();
        if (action == null) action = RESUME;
        SharedPreferences.Editor e = prefs.edit();
        String argError = "";
        switch (action) {
            case SEND_ON: {
                String slot = intent.hasExtra("slot") ? intent.getStringExtra("slot") : prefs.getString("slot", "");
                String tx = intent.hasExtra("tx") ? intent.getStringExtra("tx") : prefs.getString("tx", "medium");
                if (!BleHeartbeat.INSTANCE.isValidSlotName(slot)) argError = "slot_invalid_or_missing";
                else if (txLevel(tx) < 0) argError = "tx_invalid";
                else e.putString("slot", slot).putString("tx", tx).putBoolean("send", true);
                break;
            }
            case SEND_OFF: e.putBoolean("send", false); break;
            case LISTEN_ON: e.putBoolean("listen", true); break;
            case LISTEN_OFF: e.putBoolean("listen", false); break;
            case STOP: e.putBoolean("send", false).putBoolean("listen", false); break;
            default: break; // RESUME: keep persisted flags
        }
        if (intent != null && intent.hasExtra("wakelock") && (SEND_ON.equals(action) || LISTEN_ON.equals(action))) e.putBoolean("wakelock", intent.getBooleanExtra("wakelock", false));
        boolean saved = e.commit();
        if (!argError.isEmpty()) fail(argError, false);
        if (!saved) fail("prefs_commit_failed", false);
        sendWanted = prefs.getBoolean("send", false);
        listenWanted = prefs.getBoolean("listen", false);
        if (!sendWanted && !listenWanted) { shutDown(); return START_NOT_STICKY; }
        if (!receiverRegistered) { registerReceiver(btReceiver, new IntentFilter(BluetoothAdapter.ACTION_STATE_CHANGED)); receiverRegistered = true; }
        applyDevices();
        handler.removeCallbacks(tick);
        handler.postDelayed(tick, TICK_MS);
        return START_STICKY;
    }

    // ---- devices -------------------------------------------------------------------------

    private void applyDevices() {
        state.setSendRequested(sendWanted); state.setListenRequested(listenWanted);
        state.setSlot(prefs.getString("slot", "")); state.setTx(prefs.getString("tx", "medium"));
        Integer id = BleHeartbeat.INSTANCE.slotId(state.getSlot());
        state.setSlotId(id == null ? "" : BleHeartbeat.INSTANCE.idHex(id));
        state.setWakelock(prefs.getBoolean("wakelock", false));
        updateWakeLock();
        maybeEnableBluetooth();
        state.setBluetooth(adapter == null ? "unsupported" : (adapter.isEnabled() ? "on" : "off"));
        if (sendWanted) startAdvertising(); else stopAdvertising();
        if (listenWanted) startScan(); else stopScan();
        writeState();
    }

    /** Android 12 and older: switch the adapter on ourselves, at most once per 60 s. The STATE_ON receiver then calls applyDevices(). */
    private void maybeEnableBluetooth() {
        long now = SystemClock.elapsedRealtime();
        boolean connect = Build.VERSION.SDK_INT < 31 || granted(Manifest.permission.BLUETOOTH_CONNECT);
        boolean enabled;
        try { enabled = adapter != null && adapter.isEnabled(); } catch (RuntimeException e) { return; }
        if (!BleHeartbeat.INSTANCE.mayEnableBluetooth(sendWanted || listenWanted, adapter != null, enabled, Build.VERSION.SDK_INT, connect, now, lastBtEnableMs)) return;
        lastBtEnableMs = now;
        state.setBtEnableAttempts(state.getBtEnableAttempts() + 1);
        try { state.setBtEnableResult(adapter.enable() ? "requested" : "refused"); }
        catch (SecurityException e) { state.setBtEnableResult("denied"); }
        catch (RuntimeException e) { state.setBtEnableResult("error"); }
    }

    private boolean btReady() { return adapter != null && adapter.isEnabled(); }
    private boolean granted(String p) { return checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED; }

    private static int txLevel(String tx) {
        if (tx == null) return -1;
        switch (tx) {
            case "ultralow": return AdvertiseSettings.ADVERTISE_TX_POWER_ULTRA_LOW;
            case "low": return AdvertiseSettings.ADVERTISE_TX_POWER_LOW;
            case "medium": return AdvertiseSettings.ADVERTISE_TX_POWER_MEDIUM;
            case "high": return AdvertiseSettings.ADVERTISE_TX_POWER_HIGH;
            default: return -1;
        }
    }

    private void startAdvertising() {
        stopAdvertising();
        state.setSendError("");
        if (adapter == null) { sendFail("no_bluetooth"); return; }
        if (!adapter.isEnabled()) { sendFail("bluetooth_off"); return; }
        if (Build.VERSION.SDK_INT >= 31 && !granted(Manifest.permission.BLUETOOTH_ADVERTISE)) { sendFail("permission_missing_bluetooth_advertise"); return; }
        Integer id = BleHeartbeat.INSTANCE.slotId(state.getSlot());
        if (id == null) { sendFail("slot_invalid_or_missing"); return; }
        try {
            advertiser = adapter.getBluetoothLeAdvertiser();
            if (advertiser == null) { sendFail("advertiser_unavailable"); return; }
            byte[] payload = BleHeartbeat.INSTANCE.pack(new BleHeartbeat.Frame(BleHeartbeat.VERSION, id, currentFlags(), batteryPercent(), counter));
            if (payload == null) { sendFail("pack_failed"); return; }
            AdvertiseSettings settings = new AdvertiseSettings.Builder()
                    .setAdvertiseMode(AdvertiseSettings.ADVERTISE_MODE_LOW_POWER)
                    .setTxPowerLevel(Math.max(0, txLevel(state.getTx())))
                    .setConnectable(false).setTimeout(0).build();
            AdvertiseData data = new AdvertiseData.Builder().setIncludeDeviceName(false).setIncludeTxPowerLevel(false)
                    .addServiceData(uuid.value, payload).build();
            final AdvertiseCallback cb = new AdvertiseCallback() {
                @Override public void onStartSuccess(AdvertiseSettings s) { if (advCallback == this && !stopping) { state.setSending(true); state.setSendError(""); writeState(); } }
                @Override public void onStartFailure(int code) { if (advCallback == this && !stopping) { state.setSending(false); sendFail(BleHeartbeat.INSTANCE.advertiseFailure(code)); } }
            };
            advCallback = cb;
            advertiser.startAdvertising(settings, data, cb);
        } catch (SecurityException e) { sendFail("permission_denied_advertise"); }
        catch (RuntimeException e) { sendFail("advertise_" + e.getClass().getSimpleName()); }
    }

    private void stopAdvertising() {
        BluetoothLeAdvertiser a = advertiser; AdvertiseCallback cb = advCallback;
        advCallback = null;
        state.setSending(false);
        if (a != null && cb != null) { try { a.stopAdvertising(cb); } catch (RuntimeException ignored) { } }
    }

    private void startScan() {
        stopScan();
        state.setListenError("");
        if (adapter == null) { listenFail("no_bluetooth"); return; }
        if (!adapter.isEnabled()) { listenFail("bluetooth_off"); return; }
        if (Build.VERSION.SDK_INT >= 31) {
            if (!granted(Manifest.permission.BLUETOOTH_SCAN)) { listenFail("permission_missing_bluetooth_scan"); return; }
        } else {
            if (!granted(Manifest.permission.ACCESS_FINE_LOCATION)) { listenFail("permission_missing_location"); return; }
            LocationManager lm = (LocationManager) getSystemService(LOCATION_SERVICE);
            if (Build.VERSION.SDK_INT >= 28 && lm != null && !lm.isLocationEnabled()) { listenFail("location_off"); return; }
        }
        try {
            scanner = adapter.getBluetoothLeScanner();
            if (scanner == null) { listenFail("scanner_unavailable"); return; }
            // Filter on service data of our UUID + version byte 1. Without a filter Android delivers nothing with the screen off.
            ScanFilter filter = new ScanFilter.Builder().setServiceData(uuid.value, new byte[]{(byte) BleHeartbeat.VERSION}, new byte[]{(byte) 0xFF}).build();
            ScanSettings settings = new ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_BALANCED).setCallbackType(ScanSettings.CALLBACK_TYPE_ALL_MATCHES).setReportDelay(0).build();
            final ScanCallback cb = new ScanCallback() {
                @Override public void onScanResult(int type, ScanResult r) { if (scanCallback == this) handleResult(r); }
                @Override public void onBatchScanResults(List<ScanResult> rs) { if (scanCallback == this) for (ScanResult r : rs) handleResult(r); }
                @Override public void onScanFailed(int code) { if (scanCallback == this && !stopping) { state.setListening(false); listenFail(BleHeartbeat.INSTANCE.scanFailure(code)); } }
            };
            scanCallback = cb;
            scanner.startScan(Collections.singletonList(filter), settings, cb);
            lastScanStartMs = SystemClock.elapsedRealtime();
            state.setListening(true);
        } catch (SecurityException e) { listenFail("permission_denied_scan"); }
        catch (RuntimeException e) { listenFail("scan_" + e.getClass().getSimpleName()); }
    }

    private void stopScan() {
        BluetoothLeScanner s = scanner; ScanCallback cb = scanCallback;
        scanCallback = null;
        state.setListening(false);
        if (s != null && cb != null) { try { s.stopScan(cb); } catch (RuntimeException ignored) { } }
    }

    private void handleResult(ScanResult r) {
        ScanRecord rec = r.getScanRecord();
        byte[] data = rec == null ? null : rec.getServiceData(uuid.value);
        BleHeartbeat.Frame f = BleHeartbeat.INSTANCE.unpack(data);
        if (f == null) { rejected++; return; }
        long now = SystemClock.elapsedRealtime();
        table.observe(f, r.getRssi(), now);
        sightingsDirty = true;
        if (now - lastSightingsWriteMs >= SIGHTINGS_MIN_WRITE_MS) writeSightings();
    }

    // ---- periodic -------------------------------------------------------------------------

    private void onTick() {
        counter = BleHeartbeat.INSTANCE.nextCounter(counter);
        state.setCounter(counter);
        maybeEnableBluetooth();
        state.setBluetooth(adapter == null ? "unsupported" : (adapter.isEnabled() ? "on" : "off"));
        updateWakeLock();
        if (sendWanted && btReady()) startAdvertising(); // advertising data cannot be changed in place: restart with the new counter and state bits
        if (listenWanted && btReady()) {
            // Android may demote scans running longer than ~30 min to opportunistic mode: restart regularly.
            if (scanCallback == null || SystemClock.elapsedRealtime() - lastScanStartMs >= SCAN_RESTART_MS) startScan();
        }
        if (listenWanted) writeSightings();
        writeState();
    }

    private void updateWakeLock() {
        boolean want = prefs.getBoolean("wakelock", false) && (sendWanted || listenWanted);
        if (want) {
            if (wakeLock == null) { PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE); if (pm != null) { wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "herd:ble"); wakeLock.setReferenceCounted(false); } }
            if (wakeLock != null) wakeLock.acquire(3 * TICK_MS); // auto-expires if the service dies
        } else if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
    }

    private int batteryPercent() {
        Intent b = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (b == null) return BleHeartbeat.BATTERY_UNKNOWN;
        int level = b.getIntExtra(BatteryManager.EXTRA_LEVEL, -1), scale = b.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
        if (level < 0 || scale <= 0) return BleHeartbeat.BATTERY_UNKNOWN;
        return Math.max(0, Math.min(100, Math.round(level * 100f / scale)));
    }

    private int currentFlags() {
        boolean wifi = false, charging = false, wd = false;
        try {
            android.net.ConnectivityManager cm = (android.net.ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            if (cm != null) for (android.net.Network n : cm.getAllNetworks()) {
                android.net.NetworkCapabilities c = cm.getNetworkCapabilities(n);
                if (c != null && c.hasTransport(android.net.NetworkCapabilities.TRANSPORT_WIFI) && !c.hasTransport(android.net.NetworkCapabilities.TRANSPORT_VPN)) { wifi = true; break; }
            }
        } catch (RuntimeException ignored) { }
        try { wd = Build.VERSION.SDK_INT >= 30 && android.provider.Settings.Global.getInt(getContentResolver(), "adb_wifi_enabled", 0) == 1; } catch (RuntimeException ignored) { }
        Intent b = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (b != null) {
            int st = b.getIntExtra(BatteryManager.EXTRA_STATUS, -1);
            charging = b.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0 || st == BatteryManager.BATTERY_STATUS_CHARGING || st == BatteryManager.BATTERY_STATUS_FULL;
        }
        return BleHeartbeat.INSTANCE.flags(wifi, wd, charging);
    }

    // ---- state/files ----------------------------------------------------------------------

    private void sendFail(String err) { state.setSending(false); state.setSendError(err); fail(err, true); }
    private void listenFail(String err) { state.setListening(false); state.setListenError(err); fail(err, true); }
    private void fail(String err, boolean write) {
        state.setLastError(err); state.setLastErrorMs(System.currentTimeMillis());
        android.util.Log.w(TAG, err);
        if (write) writeState();
    }

    private void writeState() {
        state.setTimeMs(System.currentTimeMillis());
        writeFile("ble-state.json", state.toJson());
    }

    private void writeSightings() {
        lastSightingsWriteMs = SystemClock.elapsedRealtime(); sightingsDirty = false;
        writeFile("ble-sightings.json", table.toJson(System.currentTimeMillis(), lastSightingsWriteMs, rejected));
    }

    private void writeFile(String name, String content) {
        try {
            File dir = new File(getFilesDir(), "herd");
            if (!dir.exists() && !dir.mkdirs()) return;
            AtomicFile f = new AtomicFile(new File(dir, name));
            FileOutputStream out = f.startWrite();
            try { out.write(content.getBytes(StandardCharsets.UTF_8)); f.finishWrite(out); } catch (Exception e) { f.failWrite(out); }
        } catch (Exception e) { android.util.Log.e(TAG, "Could not write " + name); }
    }

    private void shutDown() {
        stopping = true;
        handler.removeCallbacksAndMessages(null);
        stopAdvertising(); stopScan();
        state.setSendRequested(false); state.setListenRequested(false);
        state.setServiceRunning(false);
        if (state.getSlot().isEmpty()) state.setSlot(prefs.getString("slot", ""));
        writeState();
        stopSelf();
    }

    @Override public void onDestroy() {
        stopping = true;
        handler.removeCallbacksAndMessages(null);
        stopAdvertising(); stopScan();
        if (receiverRegistered) { try { unregisterReceiver(btReceiver); } catch (RuntimeException ignored) { } receiverRegistered = false; }
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        super.onDestroy();
    }
    @Override public IBinder onBind(Intent intent) { return null; }

    /** Small holder so the UUID object is built once. */
    private static final class ParcelUuidHolder {
        final android.os.ParcelUuid value = new android.os.ParcelUuid(UUID.fromString(BleHeartbeat.SERVICE_UUID));
    }
}
