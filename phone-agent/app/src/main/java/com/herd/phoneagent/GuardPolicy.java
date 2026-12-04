package com.herd.phoneagent;
public final class GuardPolicy {
    public static final int MAX_RETRIES_PER_NETWORK = 6;
    public static final long STABLE_ON_RESET_MS = 300000L;
    public static final long RETRY_WINDOW_COOLDOWN_MS = 3600000L;
    private static final long[] BACKOFF_MS = {0L, 30000L, 60000L, 120000L, 240000L, 300000L};
    private GuardPolicy() { }
    public static String decide(int api, boolean permission, boolean wifi, boolean on, int retryCount, long sinceLastAttemptMs) {
        if (api < 30) return "unsupported";
        if (!permission) return "permission_missing";
        if (!wifi) return "waiting_wifi";
        if (on) return "already_enabled";
        if (retryCount >= MAX_RETRIES_PER_NETWORK) return sinceLastAttemptMs >= RETRY_WINDOW_COOLDOWN_MS ? "cooldown_elapsed" : "retry_exhausted";
        if (retryCount > 0 && sinceLastAttemptMs < retryDelayMs(retryCount)) return "backing_off";
        return "attempt";
    }
    public static long retryDelayMs(int retryCount) {
        if (retryCount <= 0) return 0L;
        return BACKOFF_MS[Math.min(retryCount, BACKOFF_MS.length - 1)];
    }
    public static boolean shouldResume(boolean resumeAction, boolean persistedEnabled) {
        return resumeAction && persistedEnabled;
    }
    public static boolean stableOnResetsBudget(long healthyForMs) {
        return healthyForMs >= STABLE_ON_RESET_MS;
    }
    public static boolean bootChanged(int storedBoot, int currentBoot) {
        return storedBoot != currentBoot;
    }
}
