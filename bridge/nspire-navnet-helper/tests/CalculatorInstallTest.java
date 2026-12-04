import com.ti.et.education.commproxy.AbstractNodeInfo;
import com.ti.et.education.commproxy.INodeID;
import com.ti.et.education.commproxy.INodeInfo;
import com.ti.et.education.commproxy.SoftwareVersion;
import com.ti.et.education.commproxy.info.NodeSWVersionsInfo;
import com.ti.et.navnetcommproxy.FileAttributesProxy;
import com.ti.et.navnetcommproxy.NavNetCommProxy;
import com.ti.et.navnetcommproxy.NavNetNodeID;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;
import java.util.Set;
import java.util.Vector;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/** Fake-device tests. Never initializes NavNet or runs the helper entry point. */
public final class CalculatorInstallTest {
    private static final String PAGE = "nspire_ai.tns";
    private static final String CONFIG = "ndless/ndless.cfg.tns";

    public static void main(String[] args) throws Exception {
        oneNodeAndSameDeviceRequired();
        checkUsesListingWithoutDownloading();
        copyOnlyMissingNdlessFiles();
        compareDownloadedPageBeforeAllowingReplacement();
        installUsesOnlyTheExistingHashAndUploadReadback();
        confirmedMismatchRemovesOnlyNewFiles();
        readbackErrorKeepsNewAndReplacedFiles();
        stalledReadbackFailsBeforeTheDeviceReturns();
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

    private static void checkUsesListingWithoutDownloading() {
        var calculator = new FakeCalculator();
        calculator.files.put(CONFIG, "config");
        String missing = NspireRemoteControl.check(calculator, calculator.node, null, null).json(null);
        expect(missing.contains("\"page\":false,\"pageSize\":null,\"pageSha256\":null"));
        calculator.files.put(PAGE, "new");
        calculator.pageSize = 3_000_000_000L;
        String found = NspireRemoteControl.check(calculator, calculator.node, null, null).json(null);
        expect(found.contains("\"page\":true,\"pageSize\":3000000000,\"pageSha256\":null"));
        expect(found.contains("\"ndlessFiles\":[\"ndless.cfg.tns\"]"));
        expect(found.contains("\"os\":\"6.4.0.74\""));
        calculator.pageSize = -1L;
        String unknown = NspireRemoteControl.check(calculator, calculator.node, null, null).json(null);
        expect(unknown.contains("\"page\":true,\"pageSize\":null,\"pageSha256\":null"));
        expect(calculator.downloads == 0);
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

    private static void installUsesOnlyTheExistingHashAndUploadReadback() throws Exception {
        var calculator = new FakeCalculator();
        var folder = Files.createTempDirectory("fake-calculator-bundle");
        var page = folder.resolve(PAGE);
        var config = folder.resolve("ndless.cfg.tns");
        var input = System.in;
        var output = System.out;
        try {
            Files.writeString(page, "new");
            Files.writeString(config, "bundled config");
            calculator.files.put(CONFIG, "user config");
            String bundled = CalculatorInstall.sha256(page);
            String[] args = {"install", "serial:fake", "6.4.0.74", page.toString(), "true", "--retry:", config.toString()};
            var printed = new ByteArrayOutputStream();
            System.setOut(new PrintStream(printed, true, StandardCharsets.UTF_8));

            calculator.files.put(PAGE, "new");
            NspireRemoteControl.install(calculator, calculator.node, args);
            expect(calculator.downloads == 1);
            expect(printed.toString(StandardCharsets.UTF_8).lines()
                    .allMatch(line -> line.startsWith("CHECK ") && line.contains(bundled)));
            expect(printed.toString(StandardCharsets.UTF_8).lines().count() == 2);

            printed.reset();
            calculator.files.put(PAGE, "old");  // Same size must still trigger a verified replacement.
            System.setIn(new ByteArrayInputStream("OK\n".getBytes(StandardCharsets.UTF_8)));
            NspireRemoteControl.install(calculator, calculator.node, args);
            expect(calculator.downloads == 3);
            expect(calculator.files.equals(Map.of(PAGE, "new", CONFIG, "user config")));
            var lines = printed.toString(StandardCharsets.UTF_8).lines().toList();
            expect(lines.size() == 4);
            expect(lines.get(1).startsWith("COPY_PENDING "));
            expect(lines.get(2).startsWith("COPY_VERIFIED "));
            expect(lines.get(3).contains("\"pageSha256\":\"" + bundled + "\""));
        } finally {
            System.setIn(input);
            System.setOut(output);
            Files.deleteIfExists(config);
            Files.deleteIfExists(page);
            Files.delete(folder);
        }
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

    private static void stalledReadbackFailsBeforeTheDeviceReturns() throws Exception {
        var entered = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        try {
            CalculatorInstall.installReadbackHash(path -> {
                entered.countDown();
                try {
                    release.await(3, TimeUnit.SECONDS);
                } catch (InterruptedException ignored) {
                    release.await(3, TimeUnit.SECONDS);  // Simulate a native call that ignores cancellation.
                }
            }, 250);
            throw new AssertionError("Expected a readback timeout");
        } catch (TimeoutException error) {
            expect(entered.getCount() == 0);
            expect(error.getMessage().equals(
                    "The calculator stopped answering; press OK on it if a message is showing, then try again"));
        } finally {
            release.countDown();
        }
    }

    @SuppressWarnings("unchecked") // The TI proxy implements generic listing methods with concrete TI types.
    private static final class FakeCalculator extends NavNetCommProxy {
        final Map<String, String> files = new HashMap<>();
        final INodeID node = new NavNetNodeID();
        Long pageSize;
        int downloads;
        boolean failReadback;

        @Override
        public INodeInfo getNodeInfo(INodeID ignored) {
            return new AbstractNodeInfo("Fake CX II CAS", (byte) 28, "", "fake", "/", 0, 0, 0, 0L, 0, 0, 0) {
                @Override
                public NodeSWVersionsInfo getNodeSWVersionsInfo() {
                    return new NodeSWVersionsInfo(new SoftwareVersion(6, 40, 0, 74), null, null);
                }
            };
        }

        @Override
        public INodeID[] getConnectedNodes() {
            return new INodeID[] {node};
        }

        @Override
        public Vector<FileAttributesProxy> enumDirectory(INodeID ignored, String folder) {
            var entries = new Vector<FileAttributesProxy>();
            if (folder.equals("/")) {
                entries.add(entry("ndless", true, 0));
                if (files.containsKey(PAGE)) {
                    entries.add(entry(PAGE, false, pageSize == null ? files.get(PAGE).length() : pageSize));
                }
            } else if (folder.equals("/ndless") && files.containsKey(CONFIG)) {
                entries.add(entry("ndless.cfg.tns", false, files.get(CONFIG).length()));
            }
            return entries;
        }

        private FileAttributesProxy entry(String name, boolean directory, long size) {
            var entry = new FileAttributesProxy();
            entry.setName(name);
            entry.setIsDirectory(directory);
            entry.setSize(size);
            return entry;
        }

        @Override
        public void receiveFileFromNode(INodeID ignored, String remote, String local) {
            try {
                download(remote, local);
            } catch (IOException error) {
                throw new AssertionError(error);
            }
        }

        @Override
        public void sendFileToNode(INodeID ignored, String local, String remote) {
            try {
                files.put(remote, Files.readString(Path.of(local)));
            } catch (IOException error) {
                throw new AssertionError(error);
            }
        }

        void download(String remote, String local) throws IOException {
            downloads++;
            if (failReadback) throw new IOException("download failed");
            Files.writeString(Path.of(local), files.get(remote));
        }

        void verify(String remote, String bundled, boolean newlyCreated) throws Exception {
            String hash = CalculatorInstall.installReadbackHash(path -> download(remote, path));
            CalculatorInstall.verifyUpload(remote, bundled, hash, newlyCreated ? files::remove : null);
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
