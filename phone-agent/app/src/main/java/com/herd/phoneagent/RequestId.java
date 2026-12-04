package com.herd.phoneagent;

public final class RequestId {
    private RequestId() { }
    public static boolean valid(String id) {
        return id != null && !id.equals("wifi-adb-guard") && id.length() >= 1 && id.length() <= 64 && id.matches("[A-Za-z0-9_-]+");
    }
}

