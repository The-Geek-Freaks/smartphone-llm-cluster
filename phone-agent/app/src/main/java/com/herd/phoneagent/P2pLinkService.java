package com.herd.phoneagent;

import android.Manifest;
import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.net.wifi.p2p.WifiP2pConfig;
import android.net.wifi.p2p.WifiP2pDevice;
import android.net.wifi.p2p.WifiP2pGroup;
import android.net.wifi.p2p.WifiP2pInfo;
import android.net.wifi.p2p.WifiP2pManager;
import android.os.*;
import android.util.AtomicFile;
import java.io.File;
import java.io.FileOutputStream;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.nio.charset.StandardCharsets;
import java.util.Enumeration;

/**
 * Wi-Fi Direct link next to the normal WLAN: one foreground service, role owner (createGroup) or client (connect).
 * Controlled only by intents from the adb shell. The passphrase is kept in SharedPreferences, never in the state file or the log.
 */
public final class P2pLinkService extends Service {
    public static final String GROUP_ON = "com.herd.phoneagent.p2p.GROUP_ON";
    public static final String JOIN = "com.herd.phoneagent.p2p.JOIN";
    public static final String OFF = "com.herd.phoneagent.p2p.OFF";
    public static final String RESUME = "com.herd.phoneagent.p2p.RESUME";
    static final String PREFS = "p2p_link";
    private static final String TAG = "P2pLink";
    private static final long TICK_MS = 10000L;
    private static final long LEAVE_TIMEOUT_MS = 3000L;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final P2pState state = new P2pState();
    private SharedPreferences prefs;
    private WifiP2pManager manager;
    private WifiP2pManager.Channel channel;
    private boolean receiverRegistered, stopping, leaving;
    private long lastAttemptMs = P2pLink.NEVER;

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            if (stopping) return;
            try { onTick(); } catch (RuntimeException e) { fail("tick_" + e.getClass().getSimpleName(), true); }
            handler.postDelayed(this, TICK_MS);
        }
    };

    private final BroadcastReceiver p2pReceiver = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent i) {
            if (stopping || leaving || i == null || !WifiP2pManager.WIFI_P2P_CONNECTION_CHANGED_ACTION.equals(i.getAction())) return;
            refreshInfo(null);
        }
    };

    @Override public void onCreate() {
        super.onCreate();
        prefs = getSharedPreferences(PREFS, 0);
        if (Build.VERSION.SDK_INT >= 26) ((NotificationManager) getSystemService(NOTIFICATION_SERVICE)).createNotificationChannel(new NotificationChannel("p2p_link", "Wi-Fi Direct link", NotificationManager.IMPORTANCE_LOW));
        PendingIntent stopIntent = PendingIntent.getService(this, 3, new Intent(this, P2pLinkService.class).setAction(OFF), PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder b = Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(this, "p2p_link") : new Notification.Builder(this);
        Notification n = b.setSmallIcon(android.R.drawable.stat_notify_sync).setContentTitle("Wi-Fi Direct link active").setContentText("Group owner or client next to the normal WLAN").setOngoing(true).addAction(new Notification.Action.Builder(null, "Stop", stopIntent).build()).build();
        startForeground(712, n);
        state.setServiceRunning(true);
        state.setSdk(Build.VERSION.SDK_INT);
        manager = (WifiP2pManager) getSystemService(WIFI_P2P_SERVICE);
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? RESUME : intent.getAction();
        if (action == null) action = RESUME;
        leaving = false;
        String err = "";
        SharedPreferences.Editor e = prefs.edit();
        switch (action) {
            case GROUP_ON:
            case JOIN: {
                if (Build.VERSION.SDK_INT < 29) { err = "api_too_old"; break; }
                String name = intent.getStringExtra("name"), pass = intent.getStringExtra("pass"), band = intent.getStringExtra("band");
                err = P2pLink.INSTANCE.validate(name, pass, band);
                if (err.isEmpty()) e.putString("wanted", GROUP_ON.equals(action) ? "owner" : "client").putString("name", name).putString("pass", pass).putString("band", P2pLink.INSTANCE.normalizeBand(band));
                break;
            }
            case OFF: e.putString("wanted", "none"); break;
            default: break; // RESUME: keep persisted values
        }
        boolean saved = e.commit();
        if (!err.isEmpty()) fail(err, false);
        if (!saved) fail("prefs_commit_failed", false);
        String wanted = prefs.getString("wanted", "none");
        state.setWanted(wanted);
        if (OFF.equals(action)) { leaveAndStop(); return START_NOT_STICKY; }
        if (!"owner".equals(wanted) && !"client".equals(wanted)) { shutDown(); return START_NOT_STICKY; }
        if (!receiverRegistered) {
            IntentFilter f = new IntentFilter(WifiP2pManager.WIFI_P2P_CONNECTION_CHANGED_ACTION);
            if (Build.VERSION.SDK_INT >= 33) registerReceiver(p2pReceiver, f, Context.RECEIVER_NOT_EXPORTED); else registerReceiver(p2pReceiver, f);
            receiverRegistered = true;
        }
        lastAttemptMs = P2pLink.NEVER;
        writeState();
        refreshInfo(this::attemptIfNeeded);
        handler.removeCallbacks(tick);
        handler.postDelayed(tick, TICK_MS);
        return START_STICKY;
    }

    // ---- Wi-Fi P2P -----------------------------------------------------------------------

    private boolean permissionOk() {
        if (Build.VERSION.SDK_INT >= 33) {
            if (checkSelfPermission(Manifest.permission.NEARBY_WIFI_DEVICES) != PackageManager.PERMISSION_GRANTED) { fail("permission_missing_nearby_wifi", true); return false; }
        } else if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED) { fail("permission_missing_location", true); return false; }
        return true;
    }

    private boolean ensureChannel() {
        if (channel != null) return true;
        if (manager == null) { fail("p2p_unavailable", true); return false; }
        try {
            channel = manager.initialize(this, Looper.getMainLooper(), () -> { channel = null; });
        } catch (SecurityException e) { fail("permission_denied_p2p", true); return false; }
        catch (RuntimeException e) { fail("p2p_init_" + e.getClass().getSimpleName(), true); return false; }
        if (channel == null) { fail("p2p_unavailable", true); return false; }
        return true;
    }

    private boolean established() {
        return P2pLink.INSTANCE.roleEstablished(state.getWanted(), state.getGroupFormed(), state.isOwner(), state.getNetworkName(), prefs.getString("name", ""));
    }

    private void onTick() {
        if (leaving) return;
        attemptIfNeeded();
        writeState();
    }

    /** Called after refreshInfo and on every tick: tries the wanted role if it is not established and the 30 s retry interval is over. */
    private void attemptIfNeeded() {
        if (stopping || leaving) return;
        long now = SystemClock.elapsedRealtime();
        if (!P2pLink.INSTANCE.mayRetry(state.getWanted(), established(), now, lastAttemptMs)) return;
        if (!permissionOk() || !ensureChannel()) { lastAttemptMs = now; return; }
        // A group in the wrong role or of another name has to go first; the next attempt follows after removal.
        if (state.getGroupFormed()) {
            lastAttemptMs = now;
            try {
                manager.removeGroup(channel, new WifiP2pManager.ActionListener() {
                    @Override public void onSuccess() { handler.postDelayed(() -> refreshInfo(() -> { lastAttemptMs = P2pLink.NEVER; attemptIfNeeded(); }), 1000L); }
                    @Override public void onFailure(int reason) { fail(P2pLink.INSTANCE.failure("remove_group", reason), true); }
                });
            } catch (SecurityException e) { fail("permission_denied_p2p", true); }
            catch (RuntimeException e) { fail("remove_group_" + e.getClass().getSimpleName(), true); }
            return;
        }
        if (Build.VERSION.SDK_INT < 29) { fail("api_too_old", true); return; }
        boolean owner = "owner".equals(state.getWanted());
        WifiP2pConfig cfg;
        try { cfg = buildConfig(); }
        catch (RuntimeException e) { lastAttemptMs = now; fail("config_" + e.getClass().getSimpleName(), true); return; }
        lastAttemptMs = now;
        state.setAttempts(state.getAttempts() + 1);
        final String op = owner ? "create_group" : "connect";
        WifiP2pManager.ActionListener l = new WifiP2pManager.ActionListener() {
            @Override public void onSuccess() { handler.postDelayed(() -> { if (!stopping && !leaving) refreshInfo(null); }, 2000L); }
            @Override public void onFailure(int reason) { fail(P2pLink.INSTANCE.failure(op, reason), true); }
        };
        try {
            if (owner) manager.createGroup(channel, cfg, l); else manager.connect(channel, cfg, l);
        } catch (SecurityException e) { fail("permission_denied_p2p", true); }
        catch (RuntimeException e) { fail(op + "_" + e.getClass().getSimpleName(), true); }
        writeState();
    }

    private WifiP2pConfig buildConfig() {
        String band = prefs.getString("band", "2");
        int b = "5".equals(band) ? WifiP2pConfig.GROUP_OWNER_BAND_5GHZ : "auto".equals(band) ? WifiP2pConfig.GROUP_OWNER_BAND_AUTO : WifiP2pConfig.GROUP_OWNER_BAND_2GHZ;
        return new WifiP2pConfig.Builder()
                .setNetworkName(prefs.getString("name", ""))
                .setPassphrase(prefs.getString("pass", ""))
                .setGroupOperatingBand(b)
                .enablePersistentMode(false)
                .build();
    }

    /** Reads connection info and group info from Android into the state, then calls after (may be null). */
    private void refreshInfo(Runnable after) {
        if (stopping || manager == null || !permissionOkQuiet() || !ensureChannelQuiet()) { if (after != null) after.run(); return; }
        try {
            manager.requestGroupInfo(channel, (WifiP2pGroup g) -> {
                if (stopping) return;
                applyGroup(g);
                try {
                    manager.requestConnectionInfo(channel, (WifiP2pInfo info) -> {
                        if (stopping) return;
                        applyInfo(info);
                        writeState();
                        if (after != null) after.run();
                    });
                } catch (RuntimeException e) { fail("request_info_" + e.getClass().getSimpleName(), true); if (after != null) after.run(); }
            });
        } catch (SecurityException e) { fail("permission_denied_p2p", true); if (after != null) after.run(); }
        catch (RuntimeException e) { fail("request_info_" + e.getClass().getSimpleName(), true); if (after != null) after.run(); }
    }

    private boolean permissionOkQuiet() {
        return Build.VERSION.SDK_INT >= 33
                ? checkSelfPermission(Manifest.permission.NEARBY_WIFI_DEVICES) == PackageManager.PERMISSION_GRANTED
                : checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED;
    }

    private boolean ensureChannelQuiet() {
        if (channel != null) return true;
        if (manager == null) return false;
        try { channel = manager.initialize(this, Looper.getMainLooper(), () -> { channel = null; }); } catch (RuntimeException e) { return false; }
        return channel != null;
    }

    private void applyGroup(WifiP2pGroup g) {
        if (g == null) { state.setNetworkName(""); state.setIface(""); state.setOwnAddress(""); state.setFrequencyMhz(0); state.setClients(0); return; }
        String name = g.getNetworkName(), iface = g.getInterface();
        state.setNetworkName(name == null ? "" : name);
        state.setIface(iface == null ? "" : iface);
        state.setOwnAddress(ipv4Of(iface));
        state.setFrequencyMhz(Build.VERSION.SDK_INT >= 29 ? g.getFrequency() : 0);
        java.util.Collection<WifiP2pDevice> cl = g.getClientList();
        state.setClients(g.isGroupOwner() && cl != null ? cl.size() : 0);
    }

    private void applyInfo(WifiP2pInfo info) {
        if (info == null || !info.groupFormed) { state.clearGroup(); return; }
        state.setGroupFormed(true);
        state.setOwner(info.isGroupOwner);
        InetAddress a = info.groupOwnerAddress;
        state.setOwnerAddress(a == null ? "" : a.getHostAddress());
    }

    private static String ipv4Of(String iface) {
        if (iface == null || iface.isEmpty()) return "";
        try {
            NetworkInterface ni = NetworkInterface.getByName(iface);
            if (ni == null) return "";
            for (Enumeration<InetAddress> en = ni.getInetAddresses(); en.hasMoreElements(); ) {
                InetAddress a = en.nextElement();
                if (a instanceof Inet4Address) return a.getHostAddress();
            }
        } catch (Exception ignored) { }
        return "";
    }

    // ---- stop ------------------------------------------------------------------------------

    /** OFF: cancelConnect + removeGroup, then stop the service (after the callback or after LEAVE_TIMEOUT_MS). */
    private void leaveAndStop() {
        leaving = true;
        handler.removeCallbacks(tick);
        final boolean[] done = {false};
        final Runnable finish = () -> { if (done[0]) return; done[0] = true; state.clearGroup(); shutDown(); };
        if (manager != null && ensureChannelQuiet()) {
            try { manager.cancelConnect(channel, new WifiP2pManager.ActionListener() { @Override public void onSuccess() { } @Override public void onFailure(int r) { } }); } catch (RuntimeException ignored) { }
            try {
                manager.removeGroup(channel, new WifiP2pManager.ActionListener() {
                    @Override public void onSuccess() { finish.run(); }
                    @Override public void onFailure(int reason) { finish.run(); }
                });
            } catch (RuntimeException e) { finish.run(); return; }
            handler.postDelayed(finish, LEAVE_TIMEOUT_MS);
        } else finish.run();
    }

    private void shutDown() {
        stopping = true;
        handler.removeCallbacksAndMessages(null);
        state.setWanted("none");
        state.setServiceRunning(false);
        writeState();
        stopSelf();
    }

    // ---- state/files -------------------------------------------------------------------------

    private void fail(String err, boolean write) {
        state.setLastError(err); state.setLastErrorMs(System.currentTimeMillis());
        android.util.Log.w(TAG, err); // error codes only, never the passphrase
        if (write) writeState();
    }

    private void writeState() {
        state.setTimeMs(System.currentTimeMillis());
        try {
            File dir = new File(getFilesDir(), "herd");
            if (!dir.exists() && !dir.mkdirs()) return;
            AtomicFile f = new AtomicFile(new File(dir, "p2p-state.json"));
            FileOutputStream out = f.startWrite();
            try { out.write(state.toJson().getBytes(StandardCharsets.UTF_8)); f.finishWrite(out); } catch (Exception e) { f.failWrite(out); }
        } catch (Exception e) { android.util.Log.e(TAG, "Could not write p2p-state.json"); }
    }

    @Override public void onDestroy() {
        stopping = true;
        handler.removeCallbacksAndMessages(null);
        if (receiverRegistered) { try { unregisterReceiver(p2pReceiver); } catch (RuntimeException ignored) { } receiverRegistered = false; }
        if (channel != null && Build.VERSION.SDK_INT >= 27) { try { channel.close(); } catch (RuntimeException ignored) { } }
        channel = null;
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
