import { useMemo, useState } from 'react';
import { CalendarIcon, Plus } from 'lucide-react';
import { useAppStore } from '../store/appStore.js';

const mockAppointments = [
  { id: 1, time: '09:00', patient: 'Emily Chen', reason: 'Annual physical', status: 'Checked in' },
  { id: 2, time: '10:30', patient: 'Marcus Lee', reason: 'Diabetes follow-up', status: 'In progress' },
  { id: 3, time: '13:00', patient: 'Nora Patel', reason: 'Cardiology consult', status: 'Scheduled' }
];

const daysOfWeek = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

export default function Dashboard() {
  const { generatedNotes } = useAppStore();
  const [currentMonth, setCurrentMonth] = useState(new Date());

  const calendar = useMemo(() => {
    const start = new Date(currentMonth.getFullYear(), currentMonth.getMonth(), 1);
    const end = new Date(currentMonth.getFullYear(), currentMonth.getMonth() + 1, 0);
    const days = [];
    const leading = start.getDay();
    for (let i = 0; i < leading; i += 1) {
      days.push(null);
    }
    for (let day = 1; day <= end.getDate(); day += 1) {
      days.push(new Date(currentMonth.getFullYear(), currentMonth.getMonth(), day));
    }
    return days;
  }, [currentMonth]);

  const changeMonth = (direction) => {
    setCurrentMonth((prev) => new Date(prev.getFullYear(), prev.getMonth() + direction, 1));
  };

  const today = new Date();

  return (
    <div className="space-y-8 p-8">
      <header className="flex items-center justify-between">
        <div>
          <p className="text-lg text-slate-500">Welcome back</p>
          <h1 className="bg-gradient-to-r from-brand-600 to-accent-500 bg-clip-text text-4xl font-extrabold text-transparent">
            Clinical Dashboard
          </h1>
        </div>
        <button className="btn-primary glowing-btn" type="button">
          <Plus size={20} />
          <span>Add Appointment</span>
        </button>
      </header>

      <section className="grid gap-8 lg:grid-cols-3">
        <div className="card lg:col-span-2">
          <div className="mb-6 flex items-center justify-between">
            <div>
              <p className="text-xl font-bold">Appointments</p>
              <p className="text-md text-slate-500">{today.toDateString()}</p>
            </div>
          </div>
          <div className="space-y-4">
            {mockAppointments.map((appointment) => (
              <article
                key={appointment.id}
                className="rounded-2xl border border-slate-200/80 bg-white/50 p-4 shadow-md transition-all hover:border-brand-300 dark:border-slate-700/80 dark:bg-slate-800/50"
              >
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-lg font-bold text-slate-800 dark:text-slate-100">{appointment.patient}</p>
                    <p className="text-sm text-slate-600 dark:text-slate-400">{appointment.reason}</p>
                  </div>
                  <span className="badge badge-success text-sm">{appointment.status}</span>
                </div>
                <p className="mt-2 text-sm font-semibold text-brand-600 dark:text-brand-400">{appointment.time}</p>
              </article>
            ))}
          </div>
        </div>

        <div className="card">
          <div className="mb-6 flex items-center justify-between">
            <div>
              <p className="text-xl font-bold">Calendar</p>
              <p className="text-md text-slate-500">
                {currentMonth.toLocaleString('default', { month: 'long', year: 'numeric' })}
              </p>
            </div>
            <div className="flex gap-2">
              <button className="btn-secondary" type="button" onClick={() => changeMonth(-1)}>
                Prev
              </button>
              <button className="btn-secondary" type="button" onClick={() => changeMonth(1)}>
                Next
              </button>
            </div>
          </div>
          <div className="grid grid-cols-7 text-center text-sm font-semibold text-slate-500">
            {daysOfWeek.map((day) => (
              <span key={day}>{day}</span>
            ))}
          </div>
          <div className="mt-4 grid grid-cols-7 gap-2">
            {calendar.map((date, index) => (
              <div
                key={index}
                className={`rounded-xl p-2 text-center text-lg font-semibold ${
                  date && date.toDateString() === today.toDateString()
                    ? 'bg-brand-500 text-white'
                    : 'text-slate-700 dark:text-slate-300'
                }`}
              >
                {date?.getDate() || ''}
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="card">
        <div className="mb-6 flex items-center gap-3">
          <CalendarIcon size={24} className="text-brand-500" />
          <p className="text-xl font-bold">Recent Generated Notes</p>
        </div>
        <div className="space-y-4">
          {generatedNotes.slice(0, 3).map((note) => (
            <div key={note.id} className="rounded-xl border border-slate-200/80 p-4 text-sm dark:border-slate-700/80">
              <p className="font-semibold text-slate-800 dark:text-slate-100">{note.createdAt}</p>
              <p className="mt-1 text-slate-600 dark:text-slate-400">{note.content?.slice(0, 180)}…</p>
            </div>
          ))}
          {!generatedNotes.length && <p className="text-md text-slate-500">No notes generated yet.</p>}
        </div>
      </section>
    </div>
  );
}
