package com.herd.phoneagent;

import android.content.*;
import android.os.Build;

/** Resumes the BLE heartbeat and the Wi-Fi Direct link after boot or package replacement, only if enabled before. */
public final class BleBootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        String a = intent == null ? null : intent.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(a) && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(a)) return;
        SharedPreferences p = context.getSharedPreferences(BleHeartbeatService.PREFS, 0);
        if (p.getBoolean("send", false) || p.getBoolean("listen", false)) start(context, new Intent(context, BleHeartbeatService.class).setAction(BleHeartbeatService.RESUME), "BleHeartbeat");
        String w = context.getSharedPreferences(P2pLinkService.PREFS, 0).getString("wanted", "none");
        if ("owner".equals(w) || "client".equals(w)) start(context, new Intent(context, P2pLinkService.class).setAction(P2pLinkService.RESUME), "P2pLink");
    }

    private static void start(Context context, Intent i, String tag) {
        try {
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(i); else context.startService(i);
        } catch (RuntimeException e) { android.util.Log.e(tag, "resume failed: " + e.getClass().getSimpleName()); }
    }
}
