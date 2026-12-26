import { useNavigate } from "react-router-dom";
import PublicNavbar from "./PublicNavbar";

export default function AboutUsScreen() {
  const navigate = useNavigate();
  return (
    <div className="min-h-screen bg-white font-sans text-[#162623] antialiased selection:bg-[#1A7D67] selection:text-white overflow-x-hidden">
      <PublicNavbar />
      <main className="pt-16 sm:pt-20">
        <section className="w-full max-w-[1440px] mx-auto px-6 sm:px-10 lg:px-16 xl:px-20 py-16 md:py-24 lg:py-28">
          <div className="flex flex-col lg:flex-row items-center justify-between gap-12 lg:gap-16">
            <div className="w-full lg:w-1/2 flex justify-center">
              <div className="relative w-full max-w-[530px] overflow-hidden rounded-2xl shadow-xl border border-zinc-200 group">
                <img
                  src="/assets/about.png"
                  alt="Personalized Care, Trusted Results"
                  className="w-full h-auto object-cover rounded-2xl transition-transform duration-700 group-hover:scale-103"
                />
              </div>
            </div>
            <div className="w-full lg:w-1/2 flex flex-col items-start">
              <div className="flex items-center gap-2 px-4 py-1.5 rounded-full border border-zinc-300 text-xs sm:text-sm text-zinc-600 uppercase font-semibold mb-6">
                <span className="size-2 rounded-full bg-[#1A7D67] animate-ping" />
                About Us
              </div>
              <h1 className="text-3xl sm:text-4xl lg:text-5xl font-medium text-zinc-800 leading-tight tracking-tight mb-4 max-w-lg">
                Personalized Care, Wherever You Are
              </h1>
              <p className="text-zinc-600 text-sm sm:text-base leading-relaxed mb-4 max-w-xl">
                Kaizen Care is an online teleconsultation platform connecting
                patients with qualified healthcare professionals. Patients can
                discover doctors, book appointments, attend secure video
                consultations, and access their consultation records through one
                convenient digital platform.
              </p>
              <p className="text-zinc-600 text-sm sm:text-base leading-relaxed mb-8 max-w-xl">
                Our goal is to make healthcare more accessible by simplifying
                the entire patient journey, from appointment booking to
                consultation completion and follow-up care.
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-6 w-full mb-8">
                <div className="flex items-start gap-3 p-3 rounded-xl">
                  <div className="h-10 w-10 rounded-xl bg-[#EEF6F3] text-[#1A7D67] flex items-center justify-center shrink-0">
                    <span className="material-symbols-outlined">
                      verified_user
                    </span>
                  </div>
                  <div>
                    <h2 className="text-sm font-semibold text-zinc-800">
                      Qualified Healthcare Professionals
                    </h2>
                    <p className="text-xs text-zinc-500 mt-0.5">
                      Connect with doctors across available medical specialties.
                    </p>
                  </div>
                </div>
                <div className="flex items-start gap-3 p-3 rounded-xl">
                  <div className="h-10 w-10 rounded-xl bg-[#EEF6F3] text-[#1A7D67] flex items-center justify-center shrink-0">
                    <span className="material-symbols-outlined">
                      description
                    </span>
                  </div>
                  <div>
                    <h2 className="text-sm font-semibold text-zinc-800">
                      Digital Health Records
                    </h2>
                    <p className="text-xs text-zinc-500 mt-0.5">
                      Access consultation summaries, doctor-issued
                      prescriptions, and available medical records securely.
                    </p>
                  </div>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-4">
                <button
                  type="button"
                  onClick={() => navigate("/find-doctors")}
                  className="bg-[#197C66] hover:bg-[#156755] text-white text-sm font-medium px-6 py-3 rounded-lg transition duration-300 shadow-sm cursor-pointer"
                >
                  Meet Our Doctors
                </button>
                <button
                  type="button"
                  onClick={() => navigate("/register")}
                  className="border border-zinc-300 hover:border-zinc-400 bg-white text-zinc-700 text-sm font-medium px-6 py-3 rounded-lg transition duration-300 cursor-pointer"
                >
                  Register As Patient
                </button>
              </div>
            </div>
          </div>
        </section>
      </main>
      <footer className="border-t border-[#577877]/20 bg-[#F0F5F7] px-6 py-8 text-xs text-[#577877] lg:px-10">
        <div className="mx-auto flex max-w-7xl flex-col items-center justify-between gap-4 sm:flex-row">
          <p>© 2026 Kaizen Care · Patient Portal. All rights reserved.</p>
          <div className="flex gap-6">
            <span>Privacy Policy</span>
            <span>Terms of Use</span>
          </div>
        </div>
      </footer>
    </div>
  );
}
