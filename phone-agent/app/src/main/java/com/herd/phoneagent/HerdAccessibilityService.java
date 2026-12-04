package com.herd.phoneagent;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.graphics.Bitmap;
import android.graphics.Path;
import android.graphics.Point;
import android.hardware.HardwareBuffer;
import android.os.Build;
import android.os.Bundle;
import android.view.Display;
import android.view.WindowManager;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import java.io.FileOutputStream;

public final class HerdAccessibilityService extends AccessibilityService {
    static volatile HerdAccessibilityService instance;
    interface Done { void finish(String code); }
    @Override protected void onServiceConnected() { super.onServiceConnected(); instance = this; }
    @Override public void onAccessibilityEvent(AccessibilityEvent event) { }
    @Override public void onInterrupt() { }
    @Override public boolean onUnbind(android.content.Intent intent) { if (instance == this) instance = null; return super.onUnbind(intent); }
    @Override public void onDestroy() { if (instance == this) instance = null; super.onDestroy(); }

    void execute(String action, int x, int y, int x2, int y2, int duration, String value, ControlCommandService owner, String id, long sequence, Done done) {
        if ("home".equals(action) || "back".equals(action)) {
            boolean ok = performGlobalAction("home".equals(action) ? GLOBAL_ACTION_HOME : GLOBAL_ACTION_BACK);
            done.finish(ok ? null : "action_failed"); return;
        }
        if ("text".equals(action)) {
            if (!ControlPolicy.text(value)) { done.finish("invalid_text"); return; }
            AccessibilityNodeInfo root = getRootInActiveWindow();
            AccessibilityNodeInfo node = root == null ? null : root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
            if (node == null || !node.isEditable() || node.isPassword() || !ControlPolicy.safeInputType(node.getInputType())) { done.finish("no_safe_editable_focus"); return; }
            Bundle args = new Bundle(); args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, value);
            done.finish(node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args) ? null : "text_failed"); return;
        }
        if ("screenshot".equals(action)) {
            if (Build.VERSION.SDK_INT < 30) { done.finish("screenshot_unsupported"); return; }
            screenshot(owner, id, sequence, done); return;
        }
        Point size = new Point(); ((WindowManager)getSystemService(WINDOW_SERVICE)).getDefaultDisplay().getRealSize(size);
        if (!ControlPolicy.point(x, y, size.x, size.y) || ("swipe".equals(action) && !ControlPolicy.point(x2, y2, size.x, size.y)) || !ControlPolicy.duration(duration)) { done.finish("invalid_gesture"); return; }
        Path path = new Path(); path.moveTo(x, y); if ("swipe".equals(action)) path.lineTo(x2, y2);
        GestureDescription g = new GestureDescription.Builder().addStroke(new GestureDescription.StrokeDescription(path, 0, duration)).build();
        boolean accepted = dispatchGesture(g, new GestureResultCallback() {
            @Override public void onCompleted(GestureDescription ignored) { done.finish(null); }
            @Override public void onCancelled(GestureDescription ignored) { done.finish("gesture_cancelled"); }
        }, null);
        if (!accepted) done.finish("gesture_rejected");
    }
    @android.annotation.TargetApi(30)
    private void screenshot(ControlCommandService owner, String id, long sequence, Done done) {
        takeScreenshot(Display.DEFAULT_DISPLAY, getMainExecutor(), new TakeScreenshotCallback() {
            @Override public void onSuccess(ScreenshotResult result) {
                HardwareBuffer buffer = result.getHardwareBuffer(); Bitmap hardware = null, bitmap = null;
                try {
                    if (!owner.isCurrent(id, sequence)) return;
                    hardware = Bitmap.wrapHardwareBuffer(buffer, result.getColorSpace());
                    if (hardware == null || hardware.getWidth() > 4096 || hardware.getHeight() > 4096) { done.finish("screenshot_invalid_size"); return; }
                    bitmap = hardware.copy(Bitmap.Config.ARGB_8888, false);
                    if (bitmap == null) { done.finish("screenshot_copy_failed"); return; }
                    android.util.AtomicFile file = owner.screenshotFile(id); FileOutputStream out = null;
                    try { out = file.startWrite(); if (!bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)) throw new java.io.IOException("compression failed"); file.finishWrite(out); }
                    catch (Exception e) { if (out != null) file.failWrite(out); throw e; }
                    done.finish(null);
                } catch (Exception e) { done.finish("screenshot_write_failed"); }
                finally { if (bitmap != null) bitmap.recycle(); if (hardware != null) hardware.recycle(); buffer.close(); }
            }
            @Override public void onFailure(int errorCode) { done.finish("screenshot_platform_error_" + errorCode); }
        });
    }
}




