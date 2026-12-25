"""Resource limits for trusted local OCR/ASR executables, no inherited secrets."""
import os
import sys
try:
    import resource
except ImportError:  # Windows limits are applied by the parent Job Object.
    resource=None


def main():
    if resource is not None:
        resource.setrlimit(resource.RLIMIT_CORE,(0,0))
        resource.setrlimit(resource.RLIMIT_CPU,(80,80))
        resource.setrlimit(resource.RLIMIT_AS,(4*1024**3,4*1024**3))
        resource.setrlimit(resource.RLIMIT_FSIZE,(2*1024**2,2*1024**2))
        resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
    os.umask(0o077)
    os.execv(sys.argv[1],sys.argv[1:])


if __name__=="__main__":
    main()
