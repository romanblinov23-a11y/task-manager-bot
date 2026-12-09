"""Short, explicitly scoped user-facing notes. Change ID only for a new release.

Technical redeploys keep the ID. Each change names roles AND an available command.
Role 'owner' means Roman, not every employee with an owner flag.
"""

CURRENT_RELEASE = {
    'id': '2026-12-09-automatic-inventory',
    'changes': [
        {
            'roles': ['owner'],
            'commands': ['founders_report'],
            'text': 'В отчете учредителям инвентаризация загружается из НИМБа автоматически: последняя утвержденная за отчетный месяц. Excel больше не обязателен. Продолжить — /founders_report.',
        },
    ],
}
