import { BarChart3, BookOpen, FileText, LogOut, ReceiptText, Sparkles, Users, UtensilsCrossed } from 'lucide-react';
import type { UserProfile } from '../types';
import { CityProfileSwitcher } from './CityProfileSwitcher';

const shoppingModes = [
  { id: 'menu', label: 'Menu', Icon: BookOpen },
  { id: 'agent', label: 'Agent', Icon: Sparkles },
  { id: 'orders', label: 'Order History', Icon: ReceiptText },
] as const;
export type ShoppingMode = (typeof shoppingModes)[number]['id'];

export function ShoppingHeader({
  user, mode, onUserUpdated, onOpenProfile, onCreateGroup, onOpenTelemetry, onOpenDocs, onLogout, onModeChange,
}: {
  user: UserProfile;
  mode: ShoppingMode;
  onUserUpdated: (user: UserProfile) => void;
  onOpenProfile: () => void;
  onCreateGroup: () => void;
  onOpenTelemetry: () => void;
  onOpenDocs: () => void;
  onLogout: () => void;
  onModeChange: (mode: ShoppingMode) => void;
}) {
  return (
    <header className="shrink-0 border-b border-stone-200 bg-white">
      <div className="mx-auto flex max-w-[1440px] items-center justify-between gap-2 px-4 py-2.5 sm:px-6">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-orange-500 to-amber-500 text-white shadow-sm">
            <UtensilsCrossed className="h-4.5 w-4.5" />
          </div>
          <div>
            <h1 className="text-base font-extrabold leading-none tracking-tight text-stone-900">
              Twiggy
            </h1>
            <span className="text-[10px] font-medium text-stone-400">
              AI Food Commerce · MCP Guarded
            </span>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <CityProfileSwitcher
            user={user}
            onUserUpdated={onUserUpdated}
            onOpenFullProfile={onOpenProfile}
          />

          <button
            type="button"
            onClick={onCreateGroup}
            className="inline-flex items-center gap-1.5 rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-xs font-semibold text-stone-700 transition hover:border-orange-300 hover:text-orange-600"
          >
            <Users className="h-3.5 w-3.5" />
            <span className="hidden md:inline">Group Order</span>
          </button>

          <button
            type="button"
            onClick={onOpenTelemetry}
            className="inline-flex items-center gap-1.5 rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-xs font-semibold text-stone-700 transition hover:border-orange-300 hover:text-orange-600"
          >
            <BarChart3 className="h-3.5 w-3.5 text-orange-500" />
            <span className="hidden md:inline">Telemetry</span>
          </button>

          <button
            type="button"
            onClick={onLogout}
            className="rounded-xl p-2 text-stone-400 transition hover:bg-stone-100 hover:text-stone-700"
            title="Sign out"
          >
            <LogOut className="h-4 w-4" />
          </button>
        </div>
      </div>
      <nav aria-label="Shopping modes" className="mx-auto flex max-w-[1440px] gap-1 px-4 sm:px-6">
        {shoppingModes.map(({ id, label, Icon }) => (
          <button type="button" key={id} aria-pressed={mode === id} onClick={() => onModeChange(id)}
            className={`inline-flex items-center gap-1.5 border-b-2 px-3 py-3 text-sm font-semibold focus-visible:outline-orange-500 sm:px-4 ${mode === id
              ? 'border-orange-600 text-orange-800' : 'border-transparent text-stone-600 hover:bg-stone-50 hover:text-stone-900'}`}>
            <Icon className="h-4 w-4" aria-hidden /> {label}
          </button>
        ))}
        <button
          type="button"
          onClick={onOpenDocs}
          className="inline-flex items-center gap-1.5 border-b-2 border-transparent px-3 py-3 text-sm font-semibold text-stone-600 hover:bg-stone-50 hover:text-stone-900 focus-visible:outline-orange-500 sm:px-4"
        >
          <FileText className="h-4 w-4" aria-hidden /> Docs
        </button>
      </nav>
    </header>
  );
}
