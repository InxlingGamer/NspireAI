"""Calculator compatibility from the remote helper's read-only CHECK record."""
import re

MODEL = "CX II CAS"
LATEST_OS = (6, 4, 0, 74)
SUPPORT = {
    (MODEL, LATEST_OS): ("supported", "supported"),
    (MODEL, (6, 2, 0, 333)): ("untested", "should work; not tested with this version yet"),
}
MODEL_NAMES = (
    (r"\bcx\s*(?:ii|2)(?:\s*-\s*t|\s+t)\s+cas\b", "CX II-T CAS"),
    (r"\bcx\s*(?:ii|2)(?:\s*-\s*t|\s+t)\b", "CX II-T"),
    (r"\bcx\s*(?:ii|2)(?:\s+(?:non[\s-]*cas|numeric))\b", "CX II"),
    (r"\bcx\s*(?:ii|2)\s+cas\b", MODEL),
    (r"\bcx\s*(?:ii|2)\b", "CX II"),
    (r"\bcx\s+cas\b", "CX CAS"),
    (r"\bcx\b", "CX"),
)


def normalize_version(version: tuple) -> tuple:
    """TI's API stores the minor version times ten: OS 6.4.0.74 arrives as 6.40.0.74
    (seen on a CX II CAS, 2026-12-03; boot2 6.2.0.7 arrived as 6.20.0.7)."""
    if len(version) == 4 and version[1] >= 10 and version[1] % 10 == 0:
        return (version[0], version[1] // 10, *version[2:])
    return version


def compatibility(record: dict) -> dict:
    # Provisional model detection. CHECK logs include the raw nodeType and
    # hardwareVersion so we can map them once we have records from hardware.
    # Until then only use recognizable product names, not guessed numeric IDs.
    names = [value for key in ("name", "platformName") if isinstance(value := record.get(key), str)]
    model = next((label for pattern, label in MODEL_NAMES
                  if any(re.search(pattern, name, re.I) for name in names)), "")
    os_version = record.get("os")
    if not isinstance(os_version, str) or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10}){3}", os_version):
        os_version = ""
    version = normalize_version(tuple(map(int, os_version.split(".")))) if os_version else ()
    os_version = ".".join(map(str, version))
    if not model or not version:
        verdict, message = "unknown", "Could not identify the calculator model or OS."
    elif (model, version) in SUPPORT:
        verdict, description = SUPPORT[model, version]
        message = f"{model}, OS {os_version}: {description}"
    else:
        verdict, message = "unsupported", f"Not supported yet: {model} {os_version}"
        if version > LATEST_OS:
            message += ". Ndless doesn't support this OS. Don't update your calculator's OS."
    return dict(model=model, os=os_version, verdict=verdict, message=message)
