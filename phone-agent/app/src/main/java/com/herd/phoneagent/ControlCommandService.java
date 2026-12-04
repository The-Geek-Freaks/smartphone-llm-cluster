package com.herd.phoneagent;

import android.app.Service;
import android.content.Intent;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.util.AtomicFile;
import org.json.JSONObject;
import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

public final class ControlCommandService extends Service {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private boolean busy;
    private long sequence;
    private int currentStartId;
    private String currentId, currentAction;
    private Runnable deadline;
    @Override public IBinder onBind(Intent intent) { return null; }
    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null) { stopSelfResult(startId); return START_NOT_STICKY; }
        String id = intent.getStringExtra("request_id"), action = intent.getStringExtra("control_action");
        if (!ControlPolicy.validId(id)) { if (busy) currentStartId = startId; else stopSelfResult(startId); return START_NOT_STICKY; }
        if (busy) { if (!id.equals(currentId)) write(id, action, "error", "busy"); currentStartId = startId; return START_NOT_STICKY; }
        busy = true; final long requestSequence = ++sequence; currentId = id; currentAction = action == null ? "" : action; currentStartId = startId;
        if (!write(id, currentAction, "running", "")) { busy = false; stopSelfResult(startId); return START_NOT_STICKY; }
        if (!ControlPolicy.action(action)) { finish("invalid_action"); return START_NOT_STICKY; }
        HerdAccessibilityService access = HerdAccessibilityService.instance;
        if (access == null) { finish("accessibility_not_enabled"); return START_NOT_STICKY; }
        deadline = () -> finishFor(requestSequence, "operation_timeout"); handler.postDelayed(deadline, 15000);
        try {
            access.execute(action, intent.getIntExtra("x", -1), intent.getIntExtra("y", -1), intent.getIntExtra("x2", -1), intent.getIntExtra("y2", -1), intent.getIntExtra("duration_ms", "tap".equals(action) ? 50 : 300), intent.getStringExtra("text"), this, id, requestSequence, error -> finishFor(requestSequence, error));
        } catch (SecurityException e) { finish("permission_denied"); }
          catch (RuntimeException e) { finish("operation_failed"); }
        return START_NOT_STICKY;
    }
    boolean isCurrent(String id, long expected) { return busy && id.equals(currentId) && sequence == expected; }
    private void finishFor(long expected, String error) { if (expected == sequence) finish(error); }
    private void finish(String error) {
        if (!busy) return; busy = false; if (deadline != null) handler.removeCallbacks(deadline); deadline = null;
        write(currentId, currentAction, error == null ? "ok" : "error", error == null ? "" : error);
        stopSelfResult(currentStartId);
    }
    AtomicFile screenshotFile(String id) { File dir = new File(getFilesDir(), "herd/control"); if (!dir.exists()) dir.mkdirs(); return new AtomicFile(new File(dir, id + ".png")); }
    private boolean write(String id, String action, String state, String error) {
        try {
            File dir = new File(getFilesDir(), "herd/control"); if (!dir.exists() && !dir.mkdirs()) return false;
            JSONObject o = new JSONObject(); o.put("request_id", id); o.put("action", action == null ? "" : action); o.put("status", state);
            if (!error.isEmpty()) o.put("error_code", error);
            if ("ok".equals(state) && "screenshot".equals(action)) o.put("image_file", "control/" + id + ".png");
            AtomicFile f = new AtomicFile(new File(dir, id + ".json")); FileOutputStream out = null;
            try { out = f.startWrite(); out.write(o.toString().getBytes(StandardCharsets.UTF_8)); f.finishWrite(out); }
            catch (Exception e) { if (out != null) f.failWrite(out); return false; }
            prune(dir, busy ? currentId : id); return true;
        } catch (Exception e) { return false; }
    }
    private void prune(File dir, String current) {
        File[] files = dir.listFiles((d, n) -> n.endsWith(".json") && ControlPolicy.validId(n.substring(0, n.length()-5)));
        if (files == null || files.length <= 32) return;
        Arrays.sort(files, (a, b) -> Long.compare(b.lastModified(), a.lastModified())); int kept = 1;
        for (File f : files) {
            String id = f.getName().substring(0, f.getName().length()-5); if (id.equals(current)) continue;
            if (kept++ < 32) continue;
            if (f.delete()) { File png = new File(dir, id + ".png"); if (png.isFile()) png.delete(); }
        }
    }
    @Override public void onDestroy() { if (busy) finish("interrupted"); handler.removeCallbacksAndMessages(null); super.onDestroy(); }
}



