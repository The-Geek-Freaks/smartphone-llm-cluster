package com.herd.phoneagent;

import android.app.Activity;
import android.content.ClipData;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.StatFs;
import android.provider.OpenableColumns;
import android.util.AtomicFile;
import android.widget.TextView;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.UUID;

public final class ArchiveShareActivity extends Activity {
    private static final java.util.concurrent.atomic.AtomicBoolean COPYING = new java.util.concurrent.atomic.AtomicBoolean();
    private TextView status;
    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved); status = new TextView(this); status.setPadding(24,24,24,24); status.setText("Herd-Archiv: preparing selected share…"); setContentView(status);
        if (saved != null) { status.setText("The activity was recreated. Check the private export manifest for its status."); return; }
        Intent i = getIntent(); String action = i.getAction();
        if (!Intent.ACTION_SEND.equals(action) && !Intent.ACTION_SEND_MULTIPLE.equals(action)) { status.setText("Unsupported share action."); return; }
        try {
            LinkedHashSet<Uri> uris = new LinkedHashSet<>();
            if (Intent.ACTION_SEND.equals(action)) { Uri uri = i.getParcelableExtra(Intent.EXTRA_STREAM); if (uri != null) uris.add(uri); }
            else { ArrayList<Uri> list = i.getParcelableArrayListExtra(Intent.EXTRA_STREAM); if (list != null) uris.addAll(list); }
            ClipData clips = i.getClipData();
            if (clips != null && clips.getItemCount() > ExportPolicy.MAX_FILES) { status.setText("Share rejected: too many items."); return; }
            if (clips != null) for (int n=0; n<clips.getItemCount(); n++) { Uri uri = clips.getItemAt(n).getUri(); if (uri != null) uris.add(uri); }
            CharSequence shared = i.getCharSequenceExtra(Intent.EXTRA_TEXT);
            if (shared != null && shared.length() > ExportPolicy.MAX_TEXT_CHARS) { status.setText("Share rejected: text too large."); return; }
            String text = shared == null ? null : shared.toString();
            if (!ExportPolicy.validText(text) || !ExportPolicy.validCount(uris.size() + (text == null ? 0 : 1)) || (uris.isEmpty() && text == null)) { status.setText("Share rejected: empty or exceeds size/count limits."); return; }
            ArrayList<Uri> input = new ArrayList<>(uris);
            if (!COPYING.compareAndSet(false,true)) { status.setText("Another share is being copied. Try again after it completes."); return; }
            try { new Thread(() -> { try { copyShare(input, text); } finally { COPYING.set(false); } }, "herd-share-copy").start(); }
            catch (RuntimeException e) { COPYING.set(false); throw e; }
        } catch (RuntimeException e) { status.setText("Share rejected: invalid input."); }
    }
    private void copyShare(ArrayList<Uri> uris, String text) {
        String id = UUID.randomUUID().toString(); File base = new File(getFilesDir(), "exports"), dir = new File(base, id);
        JSONArray items = new JSONArray(); long total = 0; int copied = 0, failed = 0; String fatal = "";
        try {
            if ((!base.exists() && !base.mkdirs()) || !dir.mkdir()) throw new IOException("export_directory_failed");
            manifest(dir, id, "running", items, 0, 0, "");
            int index=0;
            if (text != null) {
                try {
                    byte[] data=text.getBytes(StandardCharsets.UTF_8);
                    JSONObject item=copyOne(dir,index++, "shared-text.txt", "text/plain", new ByteArrayInputStream(data), total);
                    items.put(item); total+=item.getLong("size"); copied++;
                } catch (Exception e) { failed++; items.put(errorItem(index-1, failureCode(e, "text_copy_failed"))); }
                manifest(dir,id,"running",items,copied,failed,"");
            }
            for (Uri uri:uris) {
                int current=index++;
                try {
                    if (uri == null || !ExportPolicy.contentScheme(uri.getScheme())) throw new IllegalArgumentException("invalid_uri");
                    String name=displayName(uri), mime=getContentResolver().getType(uri); if (mime == null) mime="application/octet-stream"; if (mime.length()>256) mime=mime.substring(0,256);
                    InputStream stream=getContentResolver().openInputStream(uri); if (stream == null) throw new IOException("stream_unavailable");
                    JSONObject item=copyOne(dir,current,name,mime,stream,total); items.put(item); total+=item.getLong("size"); copied++;
                } catch (Exception e) { failed++; items.put(errorItem(current, failureCode(e, "copy_failed"))); }
                manifest(dir,id,"running",items,copied,failed,"");
            }
            manifest(dir,id,failed == 0 ? "complete" : "partial",items,copied,failed,"");
        } catch (Exception e) {
            fatal="export_or_manifest_failed";
            try { if (dir.isDirectory()) manifest(dir,id,"partial",items,copied,failed,fatal); } catch (Exception ignored) { }
        }
        final int ok=copied, errors=failed; final String reason=fatal;
        runOnUiThread(() -> status.setText("Herd-Archiv\nExport ID: " + id + "\nCopied: " + ok + "\nFailed: " + errors + (reason.isEmpty() ? "" : "\nManifest or storage error") + "\nOnly the selected share was copied; this is not a full backup."));
    }
    private JSONObject copyOne(File dir, int index, String name, String mime, InputStream input, long previous) throws Exception {
        String file=ExportPolicy.fileName(index); File target=new File(dir,file);
        BoundedCopy.Result result=BoundedCopy.copyFile(input,target,previous,() -> new StatFs(dir.getAbsolutePath()).getAvailableBytes());
        JSONObject o=new JSONObject(); o.put("index",index); o.put("file",file); o.put("display_name", name == null ? JSONObject.NULL : name); o.put("mime",mime); o.put("size",result.size); o.put("sha256",result.sha256); o.put("status","copied"); return o;
    }
    private String displayName(Uri uri) {
        try (Cursor cursor=getContentResolver().query(uri,new String[]{OpenableColumns.DISPLAY_NAME},null,null,null)) {
            if (cursor != null && cursor.moveToFirst() && !cursor.isNull(0)) { String s=cursor.getString(0); if (s.length()>1024) throw new IllegalArgumentException("display_name_too_long"); return s; }
        } catch (IllegalArgumentException e) { throw e; } catch (Exception ignored) { }
        return null;
    }
    private String failureCode(Exception e, String fallback) { return "partial_cleanup_failed".equals(e.getMessage()) ? "partial_cleanup_failed" : fallback; }
    private JSONObject errorItem(int index, String code) throws Exception { JSONObject o=new JSONObject(); o.put("index",index); o.put("status","error"); o.put("error_code",code); return o; }
    private void manifest(File dir, String id, String state, JSONArray items, int copied, int failed, String error) throws Exception {
        JSONObject o=new JSONObject(); o.put("export_id",id); o.put("status",state); o.put("copied_count",copied); o.put("failed_count",failed); o.put("items",items); if (!error.isEmpty()) o.put("error_code",error);
        AtomicFile file=new AtomicFile(new File(dir,"manifest.json")); FileOutputStream out=null;
        try { out=file.startWrite(); out.write(o.toString().getBytes(StandardCharsets.UTF_8)); file.finishWrite(out); }
        catch (Exception e) { if (out!=null) file.failWrite(out); throw e; }
    }
}



