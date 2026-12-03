import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;
import java.util.Set;

/** Pure unit tests. No TI classes, helper entry point, or device access. */
public final class CalculatorInstallTest {
    private static final String PAGE = "nspire_ai.tns";
    private static final String CONFIG = "ndless/ndless.cfg.tns";

    public static void main(String[] args) throws Exception {
        oneNodeAndSameDeviceRequired();
        copyOnlyMissingNdlessFiles();
        compareDownloadedPageBeforeAllowingReplacement();
        confirmedMismatchRemovesOnlyNewFiles();
        readbackErrorKeepsNewAndReplacedFiles();
    }

    private static void oneNodeAndSameDeviceRequired() {
        Object first = new Object();
        Object second = new Object();
        expect(CalculatorInstall.onlyNode(new Object[0]) == null);
        expect(CalculatorInstall.onlyNode(new Object[] {first}) == first);
        refuses("More than one calculator is connected; unplug the others",
                () -> CalculatorInstall.onlyNode(new Object[] {first, second}));
        CalculatorInstall.verifyDevice("serial:first", "serial:first", "6.4", "6.4");
        refuses("A different calculator is connected; check it again",
                () -> CalculatorInstall.verifyDevice("serial:first", "serial:second", "6.4", "6.4"));
        refuses("A different calculator is connected; check it again",
                () -> CalculatorInstall.verifyDevice("serial:first", null, "6.4", "6.4"));
        refuses("The calculator OS changed; check it again",
                () -> CalculatorInstall.verifyDevice("serial:first", "serial:first", "6.4", "6.5"));
    }

    private static void copyOnlyMissingNdlessFiles() {
        var existing = Set.of("Ndless.CFG.tns", "ndless_resources.tns");
        expect(!CalculatorInstall.needsNdlessFile(existing, "ndless.cfg.tns", false));
        expect(!CalculatorInstall.needsNdlessFile(existing, "ndless_resources.tns", false));
        expect(CalculatorInstall.needsNdlessFile(existing, "ndless_installer.tns", false));
        expect(CalculatorInstall.needsNdlessFile(existing, "ndless.cfg.tns", true));
    }

    private static void compareDownloadedPageBeforeAllowingReplacement() throws Exception {
        var calculator = new FakeCalculator();
        calculator.files.put(PAGE, "new");
        String bundled = CalculatorInstall.readbackHash(path -> calculator.download(PAGE, path));
        expect(bundled.equals("11507a0e2f5e69d5dfa40a62a1bd7b6ee57e6bcd85c67c9b8431b36fff21c437"));
        expect(!CalculatorInstall.needsPage(true, bundled, bundled, false, null));
        expect(!CalculatorInstall.needsPage(true, bundled, bundled, true, null));
        expect(CalculatorInstall.needsPage(true, bundled, bundled, false, bundled));
        expect(CalculatorInstall.needsPage(true, "partial", bundled, false, bundled));
        calculator.files.put(PAGE, "old");  // Same size, different contents.
        String old = CalculatorInstall.readbackHash(path -> calculator.download(PAGE, path));
        for (String hash : new String[] {old, null}) {
            refuses(CalculatorInstall.RECHECK_PAGE, () -> CalculatorInstall.needsPage(true, hash, bundled, false, null));
            refuses(CalculatorInstall.RECHECK_PAGE, () -> CalculatorInstall.needsPage(true, hash, bundled, false, "old bundle"));
            expect(CalculatorInstall.needsPage(true, hash, bundled, true, null));
        }
        expect(CalculatorInstall.needsPage(false, null, bundled, false, null));
        refuses("Could not list the calculator files. Run Check calculator.",
                () -> CalculatorInstall.needsPage(null, null, bundled, true, null));
    }

    private static void confirmedMismatchRemovesOnlyNewFiles() throws Exception {
        var calculator = new FakeCalculator();
        String file = "ndless/ndless_installer.tns";
        String content = "bundled installer";
        String bundled = CalculatorInstall.readbackHash(path -> Files.writeString(Path.of(path), content));
        calculator.files.put(CONFIG, "user config");
        calculator.files.put(file, "damaged installer");
        try {
            calculator.verify(file, bundled, true);
            throw new AssertionError("Expected readback mismatch");
        } catch (IllegalStateException error) {
            expect(error.getMessage().startsWith("readback mismatch for " + file));
        }
        expect(calculator.files.equals(Map.of(CONFIG, "user config")));
        expect(CalculatorInstall.needsNdlessFile(Set.of("ndless.cfg.tns"), "ndless_installer.tns", false));
        calculator.files.put(file, content);
        calculator.verify(file, bundled, true);
        expect(calculator.files.equals(Map.of(CONFIG, "user config", file, content)));

        calculator.files.put(PAGE, "damaged replacement");
        try {
            calculator.verify(PAGE, bundled, false);
            throw new AssertionError("Expected readback mismatch");
        } catch (IllegalStateException error) {
            expect(error.getMessage().startsWith("readback mismatch for " + PAGE));
        }
        expect(calculator.files.get(PAGE).equals("damaged replacement"));
    }

    private static void readbackErrorKeepsNewAndReplacedFiles() throws Exception {
        var calculator = new FakeCalculator();
        String content = "correct page";
        calculator.files.put(PAGE, content);
        String bundled = CalculatorInstall.readbackHash(path -> calculator.download(PAGE, path));
        calculator.failReadback = true;
        for (boolean newlyCreated : new boolean[] {true, false}) {
            try {
                calculator.verify(PAGE, bundled, newlyCreated);
                throw new AssertionError("Expected download failure");
            } catch (IOException error) {
                expect(error.getMessage().equals("download failed"));
            }
            expect(calculator.files.equals(Map.of(PAGE, content)));
        }
    }

    private static final class FakeCalculator {
        final Map<String, String> files = new HashMap<>();
        boolean failReadback;

        void download(String remote, String local) throws IOException {
            if (failReadback) throw new IOException("download failed");
            Files.writeString(Path.of(local), files.get(remote));
        }

        void verify(String remote, String bundled, boolean newlyCreated) throws Exception {
            CalculatorInstall.verifyUpload(remote, bundled, path -> download(remote, path),
                    newlyCreated ? files::remove : null);
        }
    }

    private static void refuses(String message, Runnable action) {
        try {
            action.run();
        } catch (IllegalStateException error) {
            if (!message.equals(error.getMessage())) throw error;
            return;
        }
        throw new AssertionError("Expected refusal: " + message);
    }

    private static void expect(boolean condition) {
        if (!condition) throw new AssertionError();
    }
}
