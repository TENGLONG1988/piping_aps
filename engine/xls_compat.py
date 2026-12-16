# -*- coding: utf-8 -*-
"""旧版 Excel (.xls BIFF) 兼容读取与转换工具。

将 .xls 转为临时 .xlsx 副本（保留全部子表、单元格值与日期），
供 column-prep / din-calc / aps-schedule 统一按 openpyxl 流程处理，不覆盖原文件。
"""
import os
import openpyxl


def convert_xls_to_xlsx(xls_path, xlsx_path=None):
    """把 .xls 转换为 .xlsx，返回目标 .xlsx 路径。"""
    try:
        import xlrd
    except ImportError as exc:
        raise RuntimeError('当前环境未安装 xlrd，暂不支持直接解析 .xls，请先另存为 .xlsx') from exc

    if not os.path.isfile(xls_path):
        raise ValueError('找不到 .xls 文件：%s' % xls_path)

    try:
        book = xlrd.open_workbook(xls_path)
    except Exception as exc:
        raise ValueError('旧版 .xls 文件解析失败，请确认文件未损坏或另存为 .xlsx：%s' % exc) from exc

    out_path = xlsx_path or (os.path.splitext(xls_path)[0] + '.xlsx')
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for sh_name in book.sheet_names():
        src = book.sheet_by_name(sh_name)
        dst = wb.create_sheet(title=sh_name[:31])
        for r in range(src.nrows):
            row_vals = []
            for c in range(src.ncols):
                cell = src.cell(r, c)
                ctype, val = cell.ctype, cell.value
                if ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    row_vals.append(None)
                elif ctype == xlrd.XL_CELL_DATE:
                    try:
                        dt = xlrd.xldate_as_datetime(val, book.datemode)
                        row_vals.append(dt.strftime('%Y-%m-%d'))
                    except Exception:
                        row_vals.append(val)
                elif ctype == xlrd.XL_CELL_BOOLEAN:
                    row_vals.append(bool(val))
                elif ctype == xlrd.XL_CELL_ERROR:
                    row_vals.append(None)
                else:
                    row_vals.append(val)
            dst.append(row_vals)
    wb.save(out_path)
    return out_path
