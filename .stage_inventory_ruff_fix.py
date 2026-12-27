from __future__ import annotations

import subprocess

path = "services/inventory/app/main.py"
content = subprocess.check_output(["git", "show", f"HEAD:{path}"])
replacements = {
    b"    async def set_stock(sku: str, payload: StockInput, db: AsyncSession = Depends(session)) -> Stock:  # noqa: B008": "    async def set_stock(\n        sku: str,\n        payload: StockInput,\n        db: AsyncSession = Depends(session),  # noqa: B008\n    ) -> Stock:",
    b"    async def reserve(payload: ReservationInput, db: AsyncSession = Depends(session)) -> ReservationOutput:  # noqa: B008": "    async def reserve(\n        payload: ReservationInput,\n        db: AsyncSession = Depends(session),  # noqa: B008\n    ) -> ReservationOutput:",
    b"    async def release(payload: ReservationInput, db: AsyncSession = Depends(session)) -> ReservationOutput:  # noqa: B008": "    async def release(\n        payload: ReservationInput,\n        db: AsyncSession = Depends(session),  # noqa: B008\n    ) -> ReservationOutput:",
}

for old, new in replacements.items():
    lines = content.splitlines(keepends=True)
    matches = [index for index, line in enumerate(lines) if line.rstrip(b"\r\n") == old]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one match for {old!r}, found {len(matches)}")
    index = matches[0]
    original = lines[index]
    ending = b"\r\n" if original.endswith(b"\r\n") else b"\n"
    replacement_lines = new.encode().split(b"\n")
    lines[index : index + 1] = [line + ending for line in replacement_lines]
    content = b"".join(lines)

blob = subprocess.check_output(["git", "hash-object", "-w", "--stdin"], input=content)
object_id = blob.decode().strip()
subprocess.run(
    ["git", "update-index", "--cacheinfo", f"100644,{object_id},{path}"],
    check=True,
)
