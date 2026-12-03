import java.util.Set;

/** Pure unit tests. No TI classes, helper entry point, or device access. */
public final class CalculatorInstallTest {
    public static void main(String[] args) {
        oneNodeAndSameDeviceRequired();
        copyOnlyMissingNdlessAndMissingOrDifferentPage();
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

    private static void copyOnlyMissingNdlessAndMissingOrDifferentPage() {
        var existing = Set.of("Ndless.CFG.tns", "ndless_resources.tns");
        expect(!CalculatorInstall.needsNdlessFile(existing, "ndless.cfg.tns"));
        expect(!CalculatorInstall.needsNdlessFile(existing, "ndless_resources.tns"));
        expect(CalculatorInstall.needsNdlessFile(existing, "ndless_installer.tns"));
        expect(CalculatorInstall.needsPage(false, null, 100, false));
        expect(CalculatorInstall.needsPage(true, 99L, 100, false));
        expect(!CalculatorInstall.needsPage(true, 100L, 100, false));
        expect(CalculatorInstall.needsPage(true, null, 100, true));
        expect(!CalculatorInstall.needsPage(true, null, 100, false));
        refuses("Could not list the calculator files. Run Check calculator.",
                () -> CalculatorInstall.needsPage(null, null, 100, true));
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
