import com.herd.phoneagent.RequestId;
public class RequestIdTest {
    private static void check(boolean expected, String id) {
        if (RequestId.valid(id) != expected) throw new AssertionError("Unexpected validation for: " + id);
    }
    public static void main(String[] args) {
        check(true, "A-z_09"); check(true, "a".repeat(64));
        check(false, null); check(false, ""); check(false, "a".repeat(65));
        check(false, "../escape"); check(false, "a.json"); check(false, "a b");
        check(false, "wifi-adb-guard"); check(false, "a/b"); check(false, "ä"); check(false, "a\n");
        System.out.println("RequestIdTest passed (12 cases)");
    }
}

