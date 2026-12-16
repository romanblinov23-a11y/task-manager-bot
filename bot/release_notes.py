"""Short, explicitly scoped user-facing notes. Change ID only for a new release.

Technical redeploys keep the ID. Each change names roles AND an available command.
Role 'owner' means Roman, not every employee with an owner flag.
"""

CURRENT_RELEASE = {
    'id': '2026-12-16-send-fp-report-now',
    'changes': [
        {
            'roles': ['owner'],
            'commands': ['view_reports'],
            'text': 'После согласования отчета по смене появилась кнопка «Отправить в чат ФП сейчас». Можно отправить сразу; повторное нажатие и отправка по расписанию не дублируют уже отправленный отчет.',
        },
    ],
}
