package com.herd.phoneagent;
import java.io.*;
import java.security.MessageDigest;
public final class BoundedCopy {
    public interface FreeBytes { long get(); }
    public static final class Result { public final long size; public final String sha256; Result(long s, String h) { size=s; sha256=h; } }
    private BoundedCopy() { }
    public static Result copyFile(InputStream input, File target, long priorTotal, FreeBytes free) throws Exception {
        File part = new File(target.getParentFile(), target.getName() + ".part");
        if (target.exists() || !part.createNewFile()) { input.close(); throw new IOException("file_collision"); }
        boolean complete = false;
        try {
            Result result;
            try (InputStream in = input; FileOutputStream out = new FileOutputStream(part)) {
                result = copy(in, out, priorTotal, free); out.flush(); out.getFD().sync();
            }
            if (target.exists() || !part.renameTo(target)) throw new IOException("rename_failed");
            complete = true; return result;
        } finally { if (!complete && part.exists() && !part.delete()) throw new IOException("partial_cleanup_failed"); }
    }
    public static Result copy(InputStream in, OutputStream out, long priorTotal, FreeBytes free) throws Exception {
        MessageDigest sha=MessageDigest.getInstance("SHA-256"); byte[] buffer=new byte[1024*1024]; long size=0;
        for (int n; (n=in.read(buffer)) != -1;) {
            if (n == 0) continue;
            if (!ExportPolicy.canWrite(size, priorTotal + size, n, free.get())) throw new IOException("limit_or_space");
            out.write(buffer,0,n); sha.update(buffer,0,n); size+=n;
        }
        StringBuilder h=new StringBuilder(); for (byte b:sha.digest()) h.append(String.format(java.util.Locale.ROOT,"%02x",b & 255));
        return new Result(size,h.toString());
    }
}



