import com.herd.phoneagent.ExportPolicy;
import com.herd.phoneagent.BoundedCopy;
import java.io.*;
import java.nio.file.*;
import java.util.Arrays;
public class ExportPolicyTest {
 static void ok(boolean v) { if (!v) throw new AssertionError(); }
 public static void main(String[] args) throws Exception {
  ok(ExportPolicy.validCount(100)); ok(!ExportPolicy.validCount(101)); ok(!ExportPolicy.validCount(-1));
  ok(ExportPolicy.validText("x".repeat(16384))); ok(!ExportPolicy.validText("x".repeat(16385)));
  ok(ExportPolicy.contentScheme("content")); ok(!ExportPolicy.contentScheme("file")); ok(!ExportPolicy.contentScheme(null));
  ok(ExportPolicy.fileName(0).equals("item-000.bin")); ok(!ExportPolicy.fileName(0).contains(".."));
  ok(!ExportPolicy.canWrite(Long.MAX_VALUE,0,1,Long.MAX_VALUE)); ok(!ExportPolicy.canWrite(0,Long.MAX_VALUE,1,Long.MAX_VALUE));
  ok(!ExportPolicy.canWrite(0,0,1,ExportPolicy.MIN_FREE_BYTES)); ok(ExportPolicy.canWrite(0,0,1,ExportPolicy.MIN_FREE_BYTES+1));
  Path d=Files.createTempDirectory("herd-export-test-"); File f=d.resolve("item-000.bin").toFile();
  try {
   BoundedCopy.Result r=BoundedCopy.copyFile(new ByteArrayInputStream("abc".getBytes("UTF-8")),f,0,()->Long.MAX_VALUE);
   ok(r.size==3 && r.sha256.equals("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")); ok(Arrays.equals(Files.readAllBytes(f.toPath()),"abc".getBytes("UTF-8")));
   try { BoundedCopy.copyFile(new ByteArrayInputStream(new byte[5]),f,0,()->Long.MAX_VALUE); throw new AssertionError(); } catch(IOException expected) { } ok(Files.size(f.toPath())==3);
   File fail=d.resolve("item-001.bin").toFile();
   try { BoundedCopy.copyFile(new ByteArrayInputStream(new byte[5]),fail,0,()->ExportPolicy.MIN_FREE_BYTES); throw new AssertionError(); } catch(IOException expected) { }
   ok(!fail.exists() && !d.resolve("item-001.bin.part").toFile().exists());
   InputStream broken=new InputStream(){public int read() throws IOException {throw new IOException("source");}};
   try { BoundedCopy.copyFile(broken,fail,0,()->Long.MAX_VALUE); throw new AssertionError(); } catch(IOException expected) { }
   ok(!fail.exists() && !d.resolve("item-001.bin.part").toFile().exists());
  } finally { Files.deleteIfExists(f.toPath()); Files.delete(d); }
  System.out.println("ExportPolicyTest passed: bounds, traversal-safe names, hash, collisions, partial cleanup and read errors");
 }
}
