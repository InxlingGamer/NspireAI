import java.io.OutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.DigestInputStream;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.Set;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/** Device selection and copy decisions shared by the remote commands. */
final class CalculatorInstall {
    static final String RECHECK_PAGE = "Run Check calculator before replacing NspireAI.";
    private static final long READBACK_TIMEOUT_MS = 30_000;
    private static final String SHA256 = "SHA-256";

    private CalculatorInstall() { }

    @FunctionalInterface
    interface FileAction {
        void run(String path) throws Exception;
    }

    static <T> T onlyNode(T[] nodes) {
        if (nodes == null || nodes.length == 0) return null;
        if (nodes.length > 1)
            throw new IllegalStateException("More than one calculator is connected; unplug the others");
        return nodes[0];
    }

    static void verifyIdentity(String expectedId, String id) {
        if (expectedId.isBlank() || !expectedId.equals(id))
            throw new IllegalStateException("A different calculator is connected; check it again");
    }

    static void verifyDevice(String expectedId, String id, String expectedOs, String os) {
        verifyIdentity(expectedId, id);
        if (expectedOs.isBlank() || !expectedOs.equals(os))
            throw new IllegalStateException("The calculator OS changed; check it again");
    }

    static boolean needsNdlessFile(Set<String> names, String name, boolean pending) {
        return pending || names.stream().noneMatch(name::equalsIgnoreCase);
    }

    static boolean needsPage(Boolean present, String hash, String bundledHash, boolean replacePage,
                             String pendingHash) {
        if (present == null)
            throw new IllegalStateException("Could not list the calculator files. Run Check calculator.");
        if (!present) return true;
        if (bundledHash.equals(hash)) return pendingHash != null;
        if (bundledHash.equals(pendingHash)) return true;
        if (!replacePage) throw new IllegalStateException(RECHECK_PAGE);
        return true;
    }

    static String sha256(Path path) throws Exception {
        MessageDigest hash = MessageDigest.getInstance(SHA256);
        try (var stream = new DigestInputStream(Files.newInputStream(path), hash)) {
            stream.transferTo(OutputStream.nullOutputStream());
        }
        return HexFormat.of().formatHex(hash.digest());
    }

    static String readbackHash(FileAction receive) throws Exception {
        Path back = Files.createTempFile("nspireai-readback", ".tns");
        try {
            Files.delete(back);
            receive.run(back.toString());
            return sha256(back);
        } finally {
            Files.deleteIfExists(back);
        }
    }

    static String installReadbackHash(FileAction receive) throws Exception {
        return installReadbackHash(receive, READBACK_TIMEOUT_MS);
    }

    static String installReadbackHash(FileAction receive, long timeoutMs) throws Exception {
        // The TI call can stay blocked even after interrupting the worker.
        var task = new FutureTask<>(() -> readbackHash(receive));
        var worker = new Thread(task, "nspire-file-readback");
        worker.setDaemon(true);
        worker.start();
        try {
            return task.get(timeoutMs, TimeUnit.MILLISECONDS);
        } catch (TimeoutException timeout) {
            throw new TimeoutException(
                    "The calculator stopped answering; press OK on it if a message is showing, then try again");
        } catch (ExecutionException failure) {
            if (failure.getCause() instanceof Exception cause) throw cause;
            throw failure;
        } finally {
            task.cancel(true);
        }
    }

    static void verifyUpload(String remote, String want, String got, FileAction deleteNewFile) throws Exception {
        if (got.equals(want)) return;
        var failure = new IllegalStateException("readback mismatch for " + remote + ": " + got + " != " + want);
        if (deleteNewFile != null) {
            try {
                deleteNewFile.run(remote);
            } catch (Exception cleanup) {
                failure.addSuppressed(cleanup);
            }
        }
        throw failure;
    }
}
