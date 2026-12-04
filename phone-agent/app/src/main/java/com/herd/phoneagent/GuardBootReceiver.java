package com.herd.phoneagent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
public final class GuardBootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context c, Intent i) {
        String a = i.getAction();
        if ((!Intent.ACTION_BOOT_COMPLETED.equals(a) && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(a)) || !c.getSharedPreferences("wifi_guard", 0).getBoolean("enabled", false)) return;
        try {
            Intent s = new Intent(c, WifiAdbGuard.class).setAction(WifiAdbGuard.RESUME);
            if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(s); else c.startService(s);
        } catch (RuntimeException e) { WifiAdbGuard.writeStatus(c, "restart_failed", false, false, e.getClass().getSimpleName()); }
    }
}
