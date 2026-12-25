"""移库建议明细导出，沿用项目现有的Excel生成方式。"""
from fractions import Fraction
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.location_catalog import location_code


HEADERS = ['仓库编码','仓库名称','项目名称','原货位','货品编号','货品名称','主单位名称',
           '主单位数量','操作单位名称','操作单位数量','转换率','目标货位','任务号','底托原货位']


def workbook_bytes(result):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = '移库任务明细'
    deep = result.get('mode') == 'deep'
    sheet.append(HEADERS + ['步骤号','初始货位'] if deep else HEADERS)
    tasks = result.get('tasks',[])
    if deep:
        tasks = [{**task, **flow, 'details': [dict(row, initial_location=row.get('location_code') or location_code(row['slot_id']),
                   slot_id=flow['source_slot'], location_code=location_code(flow['source_slot'])) for row in flow['details']]}
                 for task in tasks for flow in task.get('flows',[])]
    for task in tasks:
        destination = task.get('destination_location') or location_code(task.get('destination_slot'))
        if not destination:
            raise ValueError('移库任务缺少目标货位')
        # 与“原货位”列取同一编号，便于直接对照哪一托作底托。
        base = next((r['location_code'] for r in task.get('details',[]) if r.get('location_code') and r.get('slot_id')==task.get('base_slot')),
                    None) or task.get('base_location') or location_code(task.get('base_slot'))
        for row in task.get('details',[]):
            try:
                quantity,ratio = Fraction(str(row['base_quantity'])),Fraction(str(row['conversion_ratio']))
                if quantity<=0 or ratio<=0:
                    raise ValueError()
            except (ValueError,KeyError,ZeroDivisionError) as error:
                raise ValueError(f"{row.get('sku_id','')}的主单位数量或转换率无效") from error
            values = [row.get('warehouse_code',''),row.get('warehouse_name',''),row.get('project_name',result.get('project_name','')),
                      row.get('location_code') or location_code(row.get('slot_id')),row.get('sku_id',''),row.get('name',''),
                      row.get('base_unit',''),float(quantity),'件',float(quantity/ratio),float(ratio),destination,
                      task.get('task_no'),base]
            if deep:
                values += [task['step_no'], row['initial_location']]
            sheet.append(values)
            for cell in sheet[sheet.max_row]:
                # Codes and names remain text, including leading zeroes and '='.
                if isinstance(cell.value,str):
                    cell.data_type = 's'
                cell.alignment = Alignment(vertical='center',wrap_text=True)
            for column in (8,10,11):
                sheet.cell(sheet.max_row,column).number_format = '0.##########'
    widths = [18,32,22,30,20,48,16,18,18,20,16,30,12,30]
    if deep:
        widths += [12,30]
    for column,width in enumerate(widths,1):
        sheet.column_dimensions[get_column_letter(column)].width = width
        cell = sheet.cell(1,column)
        cell.font = Font(bold=True,color='FFFFFF')
        cell.fill = PatternFill('solid',fgColor='375B78')
        cell.alignment = Alignment(vertical='center',wrap_text=True)
    sheet.row_dimensions[1].height = 30
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
