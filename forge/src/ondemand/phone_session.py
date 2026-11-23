"""Detect the plugged-in phone and install the staging build before a mobile job."""

from ondemand.phone import Phone
from ondemand.runners import RunnerError


class InstallError(Exception):
    pass


class PhoneSession:
    def __init__(self, detector, installer):
        self.detector = detector
        self.installer = installer

    def prepare(self, platform: str) -> Phone:
        phone = self.detector.connected()
        if phone is None or phone.platform != platform:
            found = phone.platform if phone else "nothing"
            raise InstallError(f"Needed {platform}, found {found}.")
        try:
            self.installer.install(platform)
        except InstallError:
            raise
        except Exception as exc:
            raise InstallError(str(exc)) from exc
        return phone


class PhoneRunner:
    """start installs the staging build. InstallError becomes RunnerError so the job fails."""

    def __init__(self, session: PhoneSession):
        self.session = session

    def start(self, job, request) -> tuple[int, str]:
        try:
            self.session.prepare(job.platform)
        except InstallError as exc:
            raise RunnerError(str(exc)) from exc
        return 0, ""
