import io
import re
from collections import defaultdict

from openpyxl import load_workbook


SIZE_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)")


def norm_text(value):
    return re.sub(
        r"\s+",
        " ",
        str(value or "").strip(),
    ).lower()


def norm_model(value):
    text = (
        str(value or "")
        .replace("®", "")
        .strip()
    )

    return re.sub(
        r"\s+",
        " ",
        text,
    )


def norm_size(value):
    if value is None:
        return None

    text = (
        str(value)
        .strip()
        .replace(",", ".")
        .replace("-", ".")
    )

    match = SIZE_RE.match(text)

    if not match:
        return None

    number = float(match.group(1))

    if number.is_integer():
        return str(int(number))

    return f"{number:.1f}"


def qty(value):
    """
    Supplier quantity parser.

    Examples:
    5       -> 5
    5.0     -> 5
    "5"     -> 5
    "1 (49)" -> 1

    The supplier total/formula column is never read.
    """

    if value is None or value == "":
        return 0

    if isinstance(value, (int, float)):
        return int(value)

    match = re.match(
        r"\s*(-?\d+)",
        str(value),
    )

    if not match:
        return 0

    return int(match.group(1))


def header_size_columns(row):
    """
    Return [(column_index, size), ...] for a model header row.

    The size grid starts in column C and runs until the first cell that is
    not a size label such as "36 (3)". The supplier's total/formula column
    after the grid is therefore never read, wherever it is. The grid has
    grown before (a 35 column was added), so its width is not hard-coded.
    """

    columns = []

    for column_index in range(2, len(row)):
        cell = row[column_index]

        if not isinstance(cell, str) or "(" not in cell:
            break

        size = norm_size(cell)

        if not size:
            break

        columns.append((column_index, size))

    return columns


def is_model_header(row):
    """
    A real supplier model header contains the complete size grid.

    Stock cells such as "1 (49)" must NOT be mistaken for a header, so a
    long, ordered grid that covers the core adult range is required.
    """

    if len(row) < 3:
        return False

    if not row[1]:
        return False

    parsed_sizes = [
        size for _, size in header_size_columns(row)
    ]

    if len(parsed_sizes) < 10:
        return False

    if parsed_sizes[0] not in ("35", "36"):
        return False

    for required in ("36", "42", "47"):
        if required not in parsed_sizes:
            return False

    return True


def clean_color_and_width(value):
    """
    Returns:
        color, width

    Examples:
        "dark brown*"   -> ("dark brown", "standard")
        "dark brown W"  -> ("dark brown", "wide")
        "ranger green W*" also handled safely.
    """

    raw = str(value or "").strip()

    # The "*" Lithuanian marker is not part of the colour name; the
    # warehouse is decided separately by is_lithuanian_row().
    clean = raw.replace("*", "").strip()

    wide = bool(
        re.search(
            r"\bW\s*$",
            clean,
            flags=re.IGNORECASE,
        )
    )

    if wide:
        clean = re.sub(
            r"\bW\s*$",
            "",
            clean,
            flags=re.IGNORECASE,
        ).strip()

    color = norm_text(clean)
    width = "wide" if wide else "standard"

    return color, width


LT_FILL_COLORS = {
    # Light green fill the supplier uses for Lithuanian-warehouse rows
    # (legend row: "*Lietuvas noliktava/ Lithuanian stock").
    "FFD9EAD3",
    "FFB6D7A8",
}


def cell_fill_rgb(cell):
    try:
        fill = cell.fill
        if not fill or not fill.fill_type:
            return None
        color = fill.fgColor
        if color is not None and color.type == "rgb":
            return str(color.rgb).upper()
    except Exception:
        return None
    return None


def is_lithuanian_row(color_cell):
    """
    Lithuanian-warehouse rows are marked by the supplier with a light-green
    fill and usually a "*" after the colour. Some rows have only one of the
    two markers (e.g. green fill without "*", or "*" on a differently filled
    row), so either marker counts.
    """

    raw = str(getattr(color_cell, "value", "") or "")

    if "*" in raw:
        return True

    return cell_fill_rgb(color_cell) in LT_FILL_COLORS


def parse_xlsx_bytes(data: bytes):
    """
    Parse LOWA supplier XLSX.

    Rules:
    - use sheet LOWA only;
    - ignore supplier displayed totals completely;
    - use only per-size quantity cells;
    - Latvia rows go to "stock", Lithuania rows (green fill or "*")
      go to "stock_lt"; they are no longer summed;
    - keep Wide as a separate offer;
    - blank size cells mean zero;
    - strings such as "1 (49)" use leading quantity only.
    """

    workbook = load_workbook(
        io.BytesIO(data),
        data_only=True,
        read_only=True,
    )

    if "LOWA" not in workbook.sheetnames:
        raise RuntimeError(
            "Supplier workbook does not contain LOWA sheet"
        )

    sheet = workbook["LOWA"]

    cell_rows = list(
        sheet.iter_rows()
    )

    rows = [
        tuple(
            getattr(cell, "value", None)
            for cell in row
        )
        for row in cell_rows
    ]

    # stock[warehouse][key][size]; warehouse is "lv" or "lt".
    stock = {
        "lv": defaultdict(
            lambda: defaultdict(int)
        ),
        "lt": defaultdict(
            lambda: defaultdict(int)
        ),
    }

    metadata = {}

    row_index = 0

    while row_index < len(rows):
        row = rows[row_index]

        if not is_model_header(row):
            row_index += 1
            continue

        model = norm_model(row[1])

        # Only the size grid; the total/formula column is excluded.
        size_columns = header_size_columns(row)
        last_column = size_columns[-1][0] + 1

        row_index += 1

        while row_index < len(rows):
            current = rows[row_index]

            # Next model begins.
            if is_model_header(current):
                break

            # Fully blank separator row ends current model block.
            if not any(
                value not in (None, "")
                for value in current[:last_column]
            ):
                break

            color_cell = (
                current[1]
                if len(current) > 1
                else None
            )

            color_raw = str(
                color_cell or ""
            ).strip()

            # Ignore rows without a color name.
            if not color_raw:
                row_index += 1
                continue

            color, width = (
                clean_color_and_width(
                    color_raw
                )
            )

            warehouse = (
                "lt"
                if is_lithuanian_row(
                    cell_rows[row_index][1]
                )
                else "lv"
            )

            if not color:
                row_index += 1
                continue

            key = (
                model,
                color,
                width,
            )

            # Read only size cells.
            # Never read the total/formula cell.
            for column_index, size in size_columns:
                if column_index >= len(current):
                    continue

                stock[warehouse][key][size] += qty(
                    current[column_index]
                )

            metadata[key] = {
                "model": model,
                "color": color,
                "width": width,
            }

            row_index += 1

        # Do not manually advance here.
        # Outer loop will handle next header or separator.

    def ordered(quantities):
        return dict(
            sorted(
                quantities.items(),
                key=lambda item: float(
                    item[0]
                ),
            )
        )

    result = []

    for key in metadata:
        lv = stock["lv"].get(key, {})
        lt = stock["lt"].get(key, {})

        # Every size known for this offer appears in both maps, so a size
        # that disappeared from one warehouse is written back as 0.
        sizes = set(lv) | set(lt)

        result.append(
            {
                **metadata[key],
                "stock": ordered(
                    {size: lv.get(size, 0) for size in sizes}
                ),
                "stock_lt": ordered(
                    {size: lt.get(size, 0) for size in sizes}
                ),
            }
        )

    result.sort(
        key=lambda row: (
            row["model"],
            row["color"],
            row["width"],
        )
    )

    return result
