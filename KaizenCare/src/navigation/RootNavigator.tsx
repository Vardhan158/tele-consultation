import React, { useEffect } from 'react';
import { createNativeStackNavigator } from '@react-navigation/native-stack';
import { createBottomTabNavigator } from '@react-navigation/bottom-tabs';
import { ActivityIndicator, View, StyleSheet } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import {
  Home,
  Stethoscope,
  Calendar,
  FileText,
  User,
} from 'lucide-react-native';

import { useAuthStore } from '../store/authStore';
import OnboardingScreen from '../features/onboarding/screens/OnboardingScreen';
import AuthScreen from '../features/auth/screens/AuthScreen';
import DashboardScreen from '../features/dashboard/screens/DashboardScreen';
import NotificationsScreen from '../features/notifications/screens/NotificationsScreen';
import FindDoctorsScreen from '../features/doctors/screens/FindDoctorsScreen';
import DoctorProfileScreen from '../features/doctors/screens/DoctorProfileScreen';
import AppointmentsScreen from '../features/appointments/screens/AppointmentsScreen';
import AppointmentReviewScreen from '../features/appointments/screens/AppointmentReviewScreen';
import AppointmentDetailsScreen from '../features/appointments/screens/AppointmentDetailsScreen';
import MedicalRecordsScreen from '../features/records/screens/MedicalRecordsScreen';
import InsuranceScreen from '../features/insurance/screens/InsuranceScreen';
import ProfileScreen from '../features/profile/screens/ProfileScreen';
import FamilyMembersScreen from '../features/profile/screens/FamilyMembersScreen';
import SettingsScreen from '../features/profile/screens/SettingsScreen';
import VideoConsultationScreen from '../features/consultation/screens/VideoConsultationScreen';
import PainVisualizerScreen from '../features/pain-map/screens/PainVisualizerScreen';

const Stack = createNativeStackNavigator();
const Tab = createBottomTabNavigator();

function MainTabs() {
  const insets = useSafeAreaInsets();
  const bottomInset = Math.max(insets.bottom, 12);

  return (
    <Tab.Navigator
      screenOptions={{
        headerShown: false,
        tabBarActiveTintColor: '#295255',
        tabBarInactiveTintColor: '#577877',
        tabBarStyle: {
          backgroundColor: '#FFFFFF',
          borderTopColor: '#E2E8F0',
          paddingTop: 8,
          paddingBottom: bottomInset,
          height: 60 + bottomInset,
        },
        tabBarLabelStyle: {
          fontFamily: 'Poppins-Medium',
          fontSize: 11,
          marginBottom: 2,
        },
      }}
    >
      <Tab.Screen
        name="Dashboard"
        component={DashboardScreen}
        options={{
          tabBarLabel: 'Home',
          tabBarActiveBackgroundColor: '#EBF4F4',
          tabBarIcon: ({ color, size }) => (
            <Home color={color} size={size || 22} />
          ),
        }}
      />
      <Tab.Screen
        name="FindDoctors"
        component={FindDoctorsScreen}
        options={{
          tabBarLabel: 'Doctors',
          tabBarActiveBackgroundColor: '#EBF4F4',
          tabBarIcon: ({ color, size }) => (
            <Stethoscope color={color} size={size || 22} />
          ),
        }}
      />
      <Tab.Screen
        name="Appointments"
        component={AppointmentsScreen}
        options={{
          tabBarLabel: 'Visits',
          tabBarActiveBackgroundColor: '#EBF4F4',
          tabBarIcon: ({ color, size }) => (
            <Calendar color={color} size={size || 22} />
          ),
        }}
      />
      <Tab.Screen
        name="MedicalRecords"
        component={MedicalRecordsScreen}
        options={{
          tabBarLabel: 'Records',
          tabBarActiveBackgroundColor: '#EBF4F4',
          tabBarIcon: ({ color, size }) => (
            <FileText color={color} size={size || 22} />
          ),
        }}
      />
      <Tab.Screen
        name="Profile"
        component={ProfileScreen}
        options={{
          tabBarLabel: 'Profile',
          tabBarActiveBackgroundColor: '#EBF4F4',
          tabBarIcon: ({ color, size }) => (
            <User color={color} size={size || 22} />
          ),
        }}
      />
    </Tab.Navigator>
  );
}

export default function RootNavigator() {
  const { token, isLoading, loadStoredAuth } = useAuthStore();

  useEffect(() => {
    loadStoredAuth();
  }, [loadStoredAuth]);

  if (isLoading) {
    return (
      <View style={styles.center}>
        <ActivityIndicator size="large" color="#295255" />
      </View>
    );
  }

  return (
    <Stack.Navigator screenOptions={{ headerShown: false }}>
      {!token ? (
        <>
          <Stack.Screen name="Onboarding" component={OnboardingScreen} />
          <Stack.Screen name="Auth" component={AuthScreen} />
        </>
      ) : (
        <>
          <Stack.Screen name="Main" component={MainTabs} />
          <Stack.Screen
            name="AppointmentDetails"
            component={AppointmentDetailsScreen}
          />
          <Stack.Screen
            name="AppointmentReview"
            component={AppointmentReviewScreen}
          />
          <Stack.Screen name="DoctorProfile" component={DoctorProfileScreen} />
          <Stack.Screen name="FamilyMembers" component={FamilyMembersScreen} />
          <Stack.Screen
            name="VideoConsultation"
            component={VideoConsultationScreen}
          />
          <Stack.Screen
            name="PainVisualizer"
            component={PainVisualizerScreen}
          />
          <Stack.Screen name="Notifications" component={NotificationsScreen} />
          <Stack.Screen name="Insurance" component={InsuranceScreen} />
          <Stack.Screen name="Settings" component={SettingsScreen} />
        </>
      )}
    </Stack.Navigator>
  );
}

const styles = StyleSheet.create({
  center: {
    flex: 1,
    justifyContent: 'center',
    alignItems: 'center',
    backgroundColor: '#F0F5F7',
  },
});
