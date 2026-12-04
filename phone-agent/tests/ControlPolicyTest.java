import com.herd.phoneagent.ControlPolicy;
public class ControlPolicyTest {
 static void expect(boolean v) { if (!v) throw new AssertionError(); }
 public static void main(String[] args) {
  expect(ControlPolicy.validId("req_123")); expect(!ControlPolicy.validId("../x")); expect(!ControlPolicy.validId(""));
  expect(ControlPolicy.point(0,0,1080,2400)); expect(ControlPolicy.point(1079,2399,1080,2400));
  expect(!ControlPolicy.point(-1,0,1080,2400)); expect(!ControlPolicy.point(1080,0,1080,2400)); expect(!ControlPolicy.point(0,2400,1080,2400));
  expect(ControlPolicy.duration(1)); expect(ControlPolicy.duration(10000)); expect(!ControlPolicy.duration(0)); expect(!ControlPolicy.duration(10001));
  expect(ControlPolicy.text("hello")); expect(ControlPolicy.text("x".repeat(4096))); expect(!ControlPolicy.text("x".repeat(4097))); expect(!ControlPolicy.text(null));
  expect(ControlPolicy.safeInputType(1)); expect(!ControlPolicy.safeInputType(129)); expect(!ControlPolicy.safeInputType(145)); expect(!ControlPolicy.safeInputType(225)); expect(!ControlPolicy.safeInputType(18));
  expect(ControlPolicy.action("tap")); expect(ControlPolicy.action("swipe")); expect(ControlPolicy.action("text")); expect(ControlPolicy.action("screenshot")); expect(ControlPolicy.action("home")); expect(ControlPolicy.action("back")); expect(!ControlPolicy.action("shell"));
  System.out.println("ControlPolicyTest passed (28 cases)");
 }
}

