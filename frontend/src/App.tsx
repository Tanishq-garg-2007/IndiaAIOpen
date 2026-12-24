import { useEffect, useRef, useState } from 'react';
import { Check, Copy, Loader2, Users, X } from 'lucide-react';
import {
  createGroupOrder,
  fetchCart,
  getMe,
  getToken,
  logout,
  previewOrder,
  setToken,
} from './api';
import {
  type CartState,
  type ChatMessage,
  type PreviewOrderOutput,
  type TurnTelemetry,
  type UserProfile,
} from './types';
import { ChatPanel, type ChatPanelHandle } from './components/ChatPanel';
import { CartSidebar } from './components/CartSidebar';
import { BenchmarkDrawer } from './components/BenchmarkDrawer';
import { DocsDrawer } from './components/DocsDrawer';
import { GroupOrderPage } from './components/GroupOrderPage';
import { MenuPanel } from './components/MenuPanel';
import { ManualCheckout } from './components/ManualCheckout';
import { OrderHistory } from './components/OrderHistory';

import { AuthGate } from './components/AuthGate';
import { ProfileModal } from './components/ProfileModal';
import { ShoppingHeader, type ShoppingMode } from './components/ShoppingHeader';

function getGroupCodeFromPath(): string | null {
  const match = window.location.pathname.match(/^\/group\/([^/]+)\/?$/);
  return match ? decodeURIComponent(match[1]) : null;
}

export default function App() {
  const [groupCode, setGroupCode] = useState<string | null>(getGroupCodeFromPath);
  const [user, setUser] = useState<UserProfile | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [cart, setCart] = useState<CartState | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(() => crypto.randomUUID());
  const [latestTelemetry, setLatestTelemetry] = useState<TurnTelemetry | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [docsOpen, setDocsOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [mode, setMode] = useState<ShoppingMode>('agent');
  const [manualPreview, setManualPreview] = useState<PreviewOrderOutput | null>(null);
  const [previewError, setPreviewError] = useState('');
  const chatPanel = useRef<ChatPanelHandle | null>(null);
  const [shareModal, setShareModal] = useState<string | null>(null);
  const [copiedShare, setCopiedShare] = useState(false);

  useEffect(() => {
    const onPop = () => setGroupCode(getGroupCodeFromPath());
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  useEffect(() => {
    const token = getToken();
    if (!token) {
      setAuthLoading(false);
      return;
    }
    getMe()
      .then(async (u) => {
        setUser(u);
        try {
          const c = await fetchCart();
          setCart(c.cart);
        } catch {
          // ignore
        }
      })
      .catch(() => {
        setToken(null);
        setUser(null);
      })
      .finally(() => setAuthLoading(false));
  }, []);

  function navigate(path: string) {
    window.history.pushState({}, '', path);
    setGroupCode(getGroupCodeFromPath());
  }

  async function handleAuthenticated(newToken: string, profile?: UserProfile) {
    setToken(newToken);
    const u = profile ?? (await getMe());
    setUser(u);
    setMode('agent');
    setMessages([]);
    setConversationId(crypto.randomUUID());
    try {
      const c = await fetchCart();
      setCart(c.cart);
    } catch {
      setCart(null);
    }
    const pendingGroup = sessionStorage.getItem('twiggy-return-to-group');
    if (pendingGroup) {
      sessionStorage.removeItem('twiggy-return-to-group');
      navigate(`/group/${encodeURIComponent(pendingGroup)}`);
    }
  }

  async function handleLogout() {
    try {
      await logout();
    } catch (error) {
      if (!(error instanceof Error && "status" in error && error.status === 401)) {
        alert("Could not sign out. Please try again.");
        return;
      }
    }
    setToken(null);
    setUser(null);
    setCart(null);
    setMessages([]);
    setConversationId(null);
    setManualPreview(null);
    setPreviewError('');
  }

  async function handleCreateGroup() {
    try {
      const view = await createGroupOrder(cart?.restaurant_id ?? undefined);
      setShareModal(view.share_code);
    } catch (err) {
      alert(err instanceof Error ? err.message : 'Could not create group order');
    }
  }

  async function handlePreviewOrderFromSidebar() {
    setPreviewing(true);
    setPreviewError('');
    try {
      if (mode === 'menu') {
        const result = await previewOrder();
        if (result.ok && result.cart && result.confirmation_id) {
          chatPanel.current?.invalidatePreview();
          setCart(result.cart);
          setManualPreview(result);
        } else {
          setPreviewError(result.error?.message ?? 'The cart could not be previewed.');
        }
      } else {
        await chatPanel.current?.previewCart();
      }
    } catch (error) {
      setPreviewError(error instanceof Error ? error.message : 'The cart could not be previewed.');
    } finally {
      setPreviewing(false);
    }
  }

  function changeMode(next: ShoppingMode) {
    setPreviewError('');
    setMode(next);
  }

  function handleManualCartChange(next: CartState) {
    chatPanel.current?.invalidatePreview();
    setCart(next);
  }

  function handleManualOrderPlaced() {
    const token = getToken();
    setManualPreview(null);
    setCart(null);
    changeMode('orders');
    void fetchCart().then((result) => {
      if (token === getToken()) setCart(result.cart);
    }).catch(() => {});
  }

  if (authLoading) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#FAFAF8] text-sm text-stone-500">
        <Loader2 className="mr-2 h-5 w-5 animate-spin text-orange-500" /> Loading Twiggy…
      </div>
    );
  }

  if (groupCode) {
    return (
      <GroupOrderPage
        key={groupCode}
        shareCode={groupCode}
        user={user}
        onBackHome={() => navigate('/')}
        onSignIn={() => {
          sessionStorage.setItem('twiggy-return-to-group', groupCode);
          navigate('/');
        }}
        onCartImported={setCart}
      />
    );
  }

  if (!user) {
    return <AuthGate onAuthenticated={handleAuthenticated} />;
  }

  const shareUrl = shareModal ? `${window.location.origin}/group/${shareModal}` : '';

  return (
    <div className="flex h-dvh flex-col bg-[#FAFAF8]">
      {/* Top Bar */}
      <ShoppingHeader
        user={user}
        mode={mode}
        onUserUpdated={setUser}
        onOpenProfile={() => setProfileOpen(true)}
        onCreateGroup={handleCreateGroup}
        onOpenTelemetry={() => setDrawerOpen(true)}
        onOpenDocs={() => setDocsOpen(true)}
        onLogout={handleLogout}
        onModeChange={changeMode}
      />

      {/* Main Split Workspace */}
      <main className="mx-auto flex min-h-0 w-full max-w-[1440px] flex-1 flex-col gap-4 overflow-y-auto p-3 sm:p-4 lg:grid lg:grid-cols-12 lg:overflow-hidden">
        <div className={mode === 'agent' ? 'h-[70dvh] shrink-0 lg:col-span-8 lg:h-full lg:min-h-0' : 'hidden'}>
          <ChatPanel
            ref={chatPanel}
            user={user}
            messages={messages}
            setMessages={setMessages}
            conversationId={conversationId}
            setConversationId={setConversationId}
            onCartChange={setCart}
            onTelemetry={setLatestTelemetry}
          />
        </div>
        {mode === 'menu' && (
          <div className="h-[70dvh] shrink-0 lg:col-span-8 lg:h-full lg:min-h-0">
            <MenuPanel key={`${user.id}:${user.city}:${user.lat}:${user.lng}`} user={user} cart={cart} onCartChange={handleManualCartChange} />
          </div>
        )}
        {mode === 'orders' ? (
          <div className="min-h-0 flex-1 lg:col-span-12">
            <OrderHistory key={user.id} />
          </div>
        ) : (
          <div className="flex min-h-0 flex-col lg:col-span-4 lg:h-full">
            {previewError && <p role="alert" className="mb-2 rounded-xl bg-red-50 p-3 text-sm text-red-800">{previewError}</p>}
            <div className="min-h-[20rem] flex-1 lg:min-h-0">
              <CartSidebar
                user={user}
                cart={cart}
                onCartChange={handleManualCartChange}
                onPreviewOrder={handlePreviewOrderFromSidebar}
                onBrowseMenu={mode === 'agent' ? () => changeMode('menu') : undefined}
                previewing={previewing}
              />
            </div>
          </div>
        )}
      </main>

      {manualPreview && (
        <ManualCheckout preview={manualPreview} onClose={() => setManualPreview(null)} onPlaced={handleManualOrderPlaced} />
      )}

      <BenchmarkDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        latestTelemetry={latestTelemetry}
      />

      <DocsDrawer open={docsOpen} onClose={() => setDocsOpen(false)} />

      {profileOpen && (
        <ProfileModal
          user={user}
          onClose={() => setProfileOpen(false)}
          onSaved={(updated) => {
            setUser(updated);
            setProfileOpen(false);
          }}
        />
      )}

      {shareModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-stone-900/40 p-4 backdrop-blur-[1px]">
          <div className="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl">
            <div className="flex items-center justify-between">
              <h3 className="flex items-center gap-2 text-base font-bold text-stone-900">
                <Users className="h-4.5 w-4.5 text-orange-500" /> Group Order Created
              </h3>
              <button
                type="button"
                onClick={() => setShareModal(null)}
                className="rounded-lg p-1 text-stone-400 hover:bg-stone-100 hover:text-stone-700"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="mt-1.5 text-xs text-stone-500">
              Share this link with friends. Every dish added is guarded against the union of all
              members' allergens and strictest diet.
            </p>
            <div className="mt-3 flex items-center gap-2">
              <input
                readOnly
                value={shareUrl}
                className="flex-1 rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 font-mono text-xs text-stone-700"
              />
              <button
                type="button"
                onClick={() => {
                  void navigator.clipboard?.writeText(shareUrl);
                  setCopiedShare(true);
                  setTimeout(() => setCopiedShare(false), 1800);
                }}
                className="inline-flex items-center gap-1 rounded-xl bg-stone-900 px-3 py-2 text-xs font-semibold text-white hover:bg-stone-800"
              >
                {copiedShare ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
                Copy
              </button>
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShareModal(null)}
                className="rounded-xl border border-stone-200 px-3 py-2 text-xs font-medium text-stone-600 hover:bg-stone-50"
              >
                Close
              </button>
              <button
                type="button"
                onClick={() => {
                  const code = shareModal;
                  setShareModal(null);
                  navigate(`/group/${code}`);
                }}
                className="rounded-xl bg-orange-500 px-4 py-2 text-xs font-semibold text-white hover:bg-orange-600"
              >
                Open Group Page
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
