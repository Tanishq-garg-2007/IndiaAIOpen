import { ArrowLeft, Check, Share2, Users } from 'lucide-react';
import type { GroupOrderView } from '../types';

export function GroupOrderHeader({
  group, copied, onBackHome, copyLink,
}: {
  group: GroupOrderView;
  copied: boolean;
  onBackHome: () => void;
  copyLink: () => void;
}) {
  return (
    <header className="sticky top-0 z-20 border-b border-stone-200 bg-white/95 backdrop-blur">
      <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 py-3">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onBackHome}
            className="inline-flex items-center gap-1 rounded-xl border border-stone-200 px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-50"
          >
            <ArrowLeft className="h-3.5 w-3.5" /> Home
          </button>
          <div>
            <h1 className="flex items-center gap-2 text-sm font-bold text-stone-900 sm:text-base">
              <Users className="h-4 w-4 text-orange-500" />
              Group Order · <span className="font-mono text-orange-600">{group.share_code}</span>
            </h1>
            <p className="text-[11px] text-stone-500">
              {group.restaurant_name ?? 'Any restaurant'} · {group.members.length} member(s)
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={copyLink}
          className="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-stone-800"
        >
          {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Share2 className="h-3.5 w-3.5" />}
          {copied ? 'Copied!' : 'Copy Invite Link'}
        </button>
      </div>
    </header>
  );
}
