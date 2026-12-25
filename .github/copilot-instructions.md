## KoreStack browser UI

Before changing UI, read [UIElements](../KoreUI/UIElements/README.md) and
inspect the relevant [shared CSS](../KoreUI/UIElements/assets/css/) and a
working use of the component. Reuse the actual markup and classes, not a visual
approximation. Extend UIElements for missing reusable variants rather than
copying styles into a service.

- Use the shared shell, fixed-width font tokens, panels, tables and form controls.
- Use `kcui-btn` for text buttons and action links, including JS-generated ones.
  Keep buttons square and reserve pills for status tags. Do not mix compact and
  regular sizes or set control dimensions inline.
- Use `kcui-grid-input-action` or `kcui-grid-input-2action` for responsive
  field/action rows, `kcui-toolbar` for inline actions and `kcui-panel-toolbar`
  for panel chrome. Use `kcui-stack` for consistent vertical gaps.
- Check the rendered page at desktop and mobile widths, including populated
  and dynamically generated controls. Compare actual control heights and edges,
  and check for horizontal overflow. Run the [form row test](../Data/datacontrol/koreunittest/tests/KoreStack/test_ui_forms.py)
  with the KoreUnitTest file runner when changing forms.
