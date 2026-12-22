"""Keep PDF parsing outside the HTTP process, with time and memory limits."""


def main():
    import io
    import resource
    import sys

    resource.setrlimit(resource.RLIMIT_CPU, (10, 12))
    limit = 512 * 1024**2
    if sys.platform == "darwin":
        # macOS refuses RLIMIT_DATA. Inspect the worker's own resident peak in bytes.
        import os
        import threading
        import time

        def guard():
            while True:
                if resource.getrusage(resource.RUSAGE_SELF).ru_maxrss > limit:
                    os._exit(1)
                time.sleep(0.05)

        threading.Thread(target=guard, daemon=True).start()
    else:
        resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(sys.stdin.buffer.read(20 * 1024**2)))
    output = ""
    for index, page in enumerate(reader.pages):
        if index >= 150 or len(output) > 160000:
            output = output.ljust(160001)
            break
        output += (page.extract_text() or "") + "\n"
    sys.stdout.buffer.write(output[:160001].encode())


if __name__ == "__main__":
    main()
