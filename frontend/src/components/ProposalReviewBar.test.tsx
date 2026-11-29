import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ProposalReviewBar, type ProposalReviewBarProps } from './ProposalReviewBar';

function renderBar(over: Partial<ProposalReviewBarProps> = {}) {
  const props = { title: 'Chat proposal', onAccept: vi.fn(), onDiscard: vi.fn(), ...over };
  render(<ProposalReviewBar {...props} />);
  return props;
}

describe('ProposalReviewBar', () => {
  it('names what is under review and focuses Accept, so Enter accepts', async () => {
    const p = renderBar({ title: 'Continuity check · 2 of 4 left' });
    const bar = screen.getByRole('toolbar', { name: 'Review proposal' });
    expect(bar).toHaveTextContent('Continuity check · 2 of 4 left');
    expect(screen.getByRole('button', { name: 'Accept' })).toHaveFocus();

    await userEvent.keyboard('{Enter}');
    expect(p.onAccept).toHaveBeenCalledOnce();
    expect(p.onDiscard).not.toHaveBeenCalled();
  });

  it('discards from its own button', async () => {
    const p = renderBar();
    await userEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(p.onDiscard).toHaveBeenCalledOnce();
    expect(p.onAccept).not.toHaveBeenCalled();
  });

  it('says what a whole-set action does, on the buttons and in the shortcut hint', () => {
    renderBar({ acceptLabel: 'Accept all', discardLabel: 'Discard all' });
    expect(screen.getByRole('button', { name: 'Accept all' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Discard all' })).toBeInTheDocument();
    expect(screen.getByRole('toolbar')).toHaveTextContent(/accept all.*discard all/);
  });

  it('offers no diff for a set of fixes, which is always shown as one', () => {
    renderBar();
    expect(screen.queryByRole('button', { name: /show (diff|result)/i })).not.toBeInTheDocument();
  });

  it('toggles between the diff and the result of a whole-chapter proposal', async () => {
    const onToggleDiff = vi.fn();
    renderBar({ onToggleDiff, showDiff: false });
    await userEvent.click(screen.getByRole('button', { name: 'Show diff' }));
    expect(onToggleDiff).toHaveBeenCalledOnce();
  });

  it('labels the toggle by what it will show', () => {
    renderBar({ onToggleDiff: vi.fn(), showDiff: true });
    expect(screen.getByRole('button', { name: 'Show result' })).toBeInTheDocument();
  });
});
