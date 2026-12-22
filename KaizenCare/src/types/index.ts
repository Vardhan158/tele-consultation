export interface UserProfile {
  id: string;
  email: string;
  full_name: string;
  phone?: string;
  role: 'patient' | 'doctor' | 'admin';
  avatar_url?: string;
  date_of_birth?: string;
  gender?: string;
  blood_group?: string;
  address?: string;
}

export interface Doctor {
  id: string;
  full_name: string;
  name?: string;
  specialty: string;
  clinic_name?: string;
  qualification?: string;
  experience_years?: number;
  consultation_fee?: number;
  fee_paise?: number;
  total_payable_paise?: number;
  currency?: string;
  rating?: number;
  avatar_url?: string;
  bio?: string;
  supported_languages?: string[];
  languages?: string[];
  hospital_affiliation?: string;
  registration_number?: string;
}

export interface Appointment {
  id: string;
  doctor_id: string;
  patient_id: string;
  doctor_name?: string;
  specialty?: string;
  doctor_avatar?: string;
  starts_at: string;
  ends_at: string;
  status: 'scheduled' | 'completed' | 'cancelled' | 'in_progress';
  appointment_type: 'video' | 'in_person';
  fee: number;
  payment_status: 'pending' | 'paid';
  notes?: string;
}

export interface Prescription {
  id: string;
  appointment_id: string;
  doctor_name: string;
  patient_name: string;
  diagnosis: string;
  medications: {
    name: string;
    dosage: string;
    frequency: string;
    duration: string;
    instructions?: string;
  }[];
  advice?: string;
  created_at: string;
}

export interface FamilyMember {
  id: string;
  name: string;
  relation: string;
  age: number;
  gender: string;
  blood_group?: string;
}

export interface EmergencyCardData {
  patient_name: string;
  dob: string;
  blood_group: string;
  emergency_contact_name: string;
  emergency_contact_phone: string;
  allergies: string[];
  chronic_conditions: string[];
  current_medications: string[];
}
