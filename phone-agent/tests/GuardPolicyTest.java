import com.herd.phoneagent.GuardPolicy;
public class GuardPolicyTest {
    private static void test(String expected, int api, boolean permission, boolean wifi, boolean on, int retries, long sinceLastAttemptMs) {
        String actual = GuardPolicy.decide(api, permission, wifi, on, retries, sinceLastAttemptMs);
        if (!expected.equals(actual)) throw new AssertionError(expected + " != " + actual);
    }
    private static void testRecoveryCycles() {
        test("attempt",30,true,true,false,0,Long.MAX_VALUE);
        test("retry_exhausted",30,true,true,false,GuardPolicy.MAX_RETRIES_PER_NETWORK,GuardPolicy.RETRY_WINDOW_COOLDOWN_MS - 1);
        test("cooldown_elapsed",30,true,true,false,GuardPolicy.MAX_RETRIES_PER_NETWORK,GuardPolicy.RETRY_WINDOW_COOLDOWN_MS);
        test("attempt",30,true,true,false,0,Long.MAX_VALUE); // Fresh window after cooldown or a stable-on reset.
    }
    private static void testLifecycleAndBootClock() {
        if (!GuardPolicy.shouldResume(true, true)) throw new AssertionError("persisted enabled null restart");
        if (GuardPolicy.shouldResume(true, false)) throw new AssertionError("explicit stop must survive null restart");
        if (GuardPolicy.shouldResume(false, true)) throw new AssertionError("unknown action must not resume");
        if (!GuardPolicy.bootChanged(7, 8)) throw new AssertionError("boot resets monotonic timing");
        if (GuardPolicy.bootChanged(8, 8)) throw new AssertionError("same boot preserves timing");
    }
    public static void main(String[] args) {
        test("unsupported",29,true,true,false,0,Long.MAX_VALUE);
        test("permission_missing",30,false,true,false,0,Long.MAX_VALUE);
        test("waiting_wifi",30,true,false,false,0,Long.MAX_VALUE);
        test("already_enabled",30,true,true,true,0,Long.MAX_VALUE);
        test("backing_off",30,true,true,false,1,29999);
        test("attempt",30,true,true,false,1,30000);
        test("backing_off",30,true,true,false,3,119999);
        test("attempt",30,true,true,false,3,120000);
        if (GuardPolicy.retryDelayMs(99) != 300000L) throw new AssertionError("backoff cap");
        if (GuardPolicy.stableOnResetsBudget(GuardPolicy.STABLE_ON_RESET_MS - 1)) throw new AssertionError("premature stable reset");
        if (!GuardPolicy.stableOnResetsBudget(GuardPolicy.STABLE_ON_RESET_MS)) throw new AssertionError("stable reset");
        testRecoveryCycles();
        testLifecycleAndBootClock();
        if (!GuardPolicy.shouldResume(true, true)) throw new AssertionError("persisted enabled null restart");
        if (GuardPolicy.shouldResume(true, false)) throw new AssertionError("explicit stop must survive null restart");
        if (GuardPolicy.shouldResume(false, true)) throw new AssertionError("unknown action must not resume");
        System.out.println("GuardPolicyTest passed (20 cases)");
    }
}
