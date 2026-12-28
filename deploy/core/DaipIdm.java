import com.meicloud.idm.sync.IDMSync;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;

// Optional Java 17 source launcher. Only the two documented V5 calls run here.
class DaipIdm {
    public static void main(String[] args) throws Exception {
        PrintStream result = System.out;
        System.setOut(new PrintStream(OutputStream.nullOutputStream()));
        try (BufferedReader input = new BufferedReader(
                new InputStreamReader(System.in, StandardCharsets.UTF_8))) {
            String host = input.readLine();
            String key = input.readLine();
            String secret = input.readLine();
            String since = input.readLine();
            IDMSync sync = new IDMSync(key, secret);
            String orgs = sync.getIdmOrgs(host, since);
            String users = sync.getIdmUsers(host, since);
            result.write(("[" + orgs + "," + users + "]").getBytes(StandardCharsets.UTF_8));
            result.flush();
        }
    }
}
