import { NavLink } from 'react-router-dom';
import {
  LayoutDashboard,
  FileText,
  Users,
  Settings,
  Workflow,
  LogOut,
  ShieldCheck,
  Moon,
  Sun
} from 'lucide-react';
import { useAuth } from '../store/AuthContext.jsx';

const navItems = [
  { to: '/', label: 'Dashboard', icon: LayoutDashboard, roles: ['admin', 'clinician', 'viewer'] },
  { to: '/generate', label: 'Generate Note', icon: FileText, roles: ['admin', 'clinician'] },
  { to: '/services', label: 'Services', icon: Workflow, roles: ['admin'] },
  { to: '/patients', label: 'Patients', icon: Users, roles: ['admin', 'clinician'] },
  { to: '/settings', label: 'Settings', icon: Settings, roles: ['admin'] }
];

export default function Sidebar({ darkMode, onToggleDarkMode }) {
  const { logout, userRole } = useAuth();

  return (
    <aside className="flex w-72 flex-col bg-slate-50 p-6 dark:bg-slate-900">
      <div className="mb-8 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <ShieldCheck className="text-brand-500" size={28} />
          <div>
            <h1 className="bg-gradient-to-r from-brand-500 to-accent-500 bg-clip-text text-xl font-bold text-transparent">
              Nevis Medical
            </h1>
            <p className="text-xs text-slate-500">HIPAA Compliant</p>
          </div>
        </div>
      </div>

      <nav className="flex flex-1 flex-col space-y-2">
        {navItems
          .filter((item) => item.roles.includes(userRole))
          .map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) =>
                  `flex items-center gap-3 rounded-xl px-3 py-2 text-sm font-medium transition-all ${
                    isActive
                      ? 'bg-brand-500/10 font-semibold text-brand-600 dark:text-brand-300'
                      : 'text-slate-500 hover:bg-slate-200/50 dark:text-slate-400 dark:hover:bg-slate-800/50'
                  }`
                }
              >
                <Icon size={20} />
                <span>{item.label}</span>
              </NavLink>
            );
          })}
      </nav>

      <div className="space-y-4">
        <button
          type="button"
          onClick={onToggleDarkMode}
          className="flex w-full items-center justify-between rounded-xl border border-slate-200 px-3 py-2 text-sm transition-colors hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
        >
          <span className="font-medium">Dark Mode</span>
          {darkMode ? <Moon size={18} /> : <Sun size={18} />}
        </button>
        <button
          type="button"
          onClick={logout}
          className="btn-secondary w-full"
        >
          <LogOut size={16} /> <span>Logout</span>
        </button>
        <p className="text-center text-xs text-slate-500">Version 1.0 • Role: {userRole}</p>
      </div>
    </aside>
  );
}
