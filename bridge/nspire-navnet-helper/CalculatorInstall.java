import java.io.OutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.DigestInputStream;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.Set;

/** Device selection and copy decisions shared by the remote commands. */
final class CalculatorInstall {
    static final String RECHECK_PAGE = "Run Check calculator before replacing NspireAI.";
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

    static void verifyUpload(String remote, String want, FileAction receive, FileAction delete) throws Exception {
        try {
            String got = readbackHash(receive);
            if (!got.equals(want))
                throw new IllegalStateException("readback mismatch for " + remote + ": " + got + " != " + want);
        } catch (Exception failure) {
            if (delete != null) {
                try {
                    delete.run(remote);
                } catch (Exception cleanup) {
                    failure.addSuppressed(cleanup);
                }
            }
            throw failure;
        }
    }
}
