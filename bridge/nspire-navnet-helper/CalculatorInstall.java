import java.util.Set;

/** Device selection and copy decisions shared by the remote commands. */
final class CalculatorInstall {
    private CalculatorInstall() { }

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

    static boolean needsNdlessFile(Set<String> names, String name) {
        return names.stream().noneMatch(name::equalsIgnoreCase);
    }

    static boolean needsPage(Boolean present, Long size, long bundledSize, boolean replaceUnknown) {
        if (present == null)
            throw new IllegalStateException("Could not list the calculator files. Run Check calculator.");
        if (!present) return true;
        if (size != null) return size != bundledSize;
        return replaceUnknown;
    }
}
