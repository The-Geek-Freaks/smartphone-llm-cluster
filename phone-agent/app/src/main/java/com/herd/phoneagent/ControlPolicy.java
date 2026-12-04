package com.herd.phoneagent;
public final class ControlPolicy {
    private ControlPolicy() { }
    public static boolean validId(String id) { return RequestId.valid(id); }
    public static boolean point(int x, int y, int width, int height) { return width > 0 && height > 0 && x >= 0 && y >= 0 && x < width && y < height; }
    public static boolean duration(int ms) { return ms >= 1 && ms <= 10000; }
    public static boolean safeInputType(int inputType) { int cls = inputType & 15, variation = inputType & 4080; return !(cls == 1 && (variation == 128 || variation == 144 || variation == 224)) && !(cls == 2 && variation == 16); }
    public static boolean text(String text) { return text != null && text.length() <= 4096; }
    public static boolean action(String a) { return "tap".equals(a) || "swipe".equals(a) || "text".equals(a) || "home".equals(a) || "back".equals(a) || "screenshot".equals(a); }
}

