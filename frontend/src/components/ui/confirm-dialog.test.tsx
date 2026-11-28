import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ConfirmDialog } from './confirm-dialog';

function renderDialog(destructive = false) {
  const props = { onConfirm: vi.fn(), onCancel: vi.fn() };
  render(
    <ConfirmDialog
      title="Delete “Chapter 1”?"
      description="Its text and its chat are deleted for good."
      confirmLabel="Delete"
      destructive={destructive}
      {...props}
    />,
  );
  return props;
}

describe('ConfirmDialog', () => {
  it('opens as a modal named by its title and described by its text', () => {
    renderDialog();
    const dialog = screen.getByRole('dialog', { name: 'Delete “Chapter 1”?' });
    expect(dialog).toHaveAttribute('open');
    expect(dialog).toHaveAccessibleDescription('Its text and its chat are deleted for good.');
  });

  it('confirms from its own button', async () => {
    const p = renderDialog();
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    expect(p.onConfirm).toHaveBeenCalledOnce();
    expect(p.onCancel).not.toHaveBeenCalled();
  });

  it('starts on Cancel for a destructive action, so Enter does not destroy', async () => {
    const p = renderDialog(true);
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus();
    await userEvent.keyboard('{Enter}');
    expect(p.onCancel).toHaveBeenCalledOnce();
    expect(p.onConfirm).not.toHaveBeenCalled();
  });

  it('starts on the action when it is safe to take', () => {
    renderDialog(false);
    expect(screen.getByRole('button', { name: 'Delete' })).toHaveFocus();
  });

  it('cancels on Escape', () => {
    const p = renderDialog(true);
    // What the browser fires on a modal dialog when Escape is pressed.
    fireEvent(screen.getByRole('dialog'), new Event('cancel', { cancelable: true }));
    expect(p.onCancel).toHaveBeenCalledOnce();
    expect(p.onConfirm).not.toHaveBeenCalled();
  });

  it('cancels on a press on the backdrop, but not inside the dialog', async () => {
    const p = renderDialog(true);
    await userEvent.click(screen.getByText('Its text and its chat are deleted for good.'));
    expect(p.onCancel).not.toHaveBeenCalled();
    // The backdrop is outside the panel, so the press lands on the dialog element itself.
    await userEvent.click(screen.getByRole('dialog'));
    expect(p.onCancel).toHaveBeenCalledOnce();
  });
});
