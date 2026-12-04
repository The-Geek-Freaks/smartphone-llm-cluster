package com.herd.phoneagent;

public final class ExportPolicy {
    public static final int MAX_FILES = 100;
    public static final long MAX_FILE_BYTES = 512L * 1024 * 1024;
    public static final long MAX_TOTAL_BYTES = 2L * 1024 * 1024 * 1024;
    public static final long MIN_FREE_BYTES = 512L * 1024 * 1024;
    public static final int MAX_TEXT_CHARS = 16384;
    private ExportPolicy() { }
    public static boolean validCount(int count) { return count >= 0 && count <= MAX_FILES; }
    public static boolean validText(String text) { return text == null || text.length() <= MAX_TEXT_CHARS; }
    public static boolean canWrite(long file, long total, long next, long available) {
        return file >= 0 && total >= 0 && next >= 0 && file <= MAX_FILE_BYTES && total <= MAX_TOTAL_BYTES && next <= MAX_FILE_BYTES - file && next <= MAX_TOTAL_BYTES - total && available >= MIN_FREE_BYTES && next <= available - MIN_FREE_BYTES;
    }
    public static String fileName(int index) { if (index < 0 || index >= MAX_FILES) throw new IllegalArgumentException(); return String.format(java.util.Locale.ROOT, "item-%03d.bin", index); }
    public static boolean contentScheme(String scheme) { return "content".equalsIgnoreCase(scheme); }
}
