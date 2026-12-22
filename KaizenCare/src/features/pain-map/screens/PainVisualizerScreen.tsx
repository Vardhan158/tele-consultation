import React, { useState } from 'react';
import {
  View,
  Text,
  TouchableOpacity,
  SafeAreaView,
  TextInput,
  Alert,
} from 'react-native';
import { apiClient } from '../../../api/client';

export default function PainVisualizerScreen({ route, navigation }: any) {
  const { appointmentId } = route.params || {};
  const [painArea, setPainArea] = useState('Head / Neck');
  const [severity, setSeverity] = useState('Moderate (5/10)');
  const [notes, setNotes] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const handleSavePainMap = async () => {
    try {
      setSubmitting(true);
      await apiClient.post(
        `/patient/appointments/${appointmentId || 'default'}/pain-map`,
        {
          pain_area: painArea,
          severity,
          notes,
        },
      );
      Alert.alert('Success', 'Pain map annotation saved successfully.');
      navigation.goBack();
    } catch (err: any) {
      Alert.alert('Error', err.message || 'Failed to save pain map.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7] p-5">
      <View className="bg-white rounded-3xl p-6 shadow-sm border border-slate-100 flex-1 justify-between">
        <View>
          <Text className="text-2xl font-bold text-[#162623] mb-1">
            3D Pain & Symptom Visualizer
          </Text>
          <Text className="text-sm text-[#577877] mb-6">
            Select your primary symptom location and pain intensity
          </Text>

          <Text className="text-sm font-semibold text-[#162623] mb-2">
            Pain Location / Area
          </Text>
          <TextInput
            className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-4"
            value={painArea}
            onChangeText={setPainArea}
            placeholder="e.g. Chest, Lower Back, Head"
            placeholderTextColor="#94a3b8"
          />

          <Text className="text-sm font-semibold text-[#162623] mb-2">
            Severity Level
          </Text>
          <TextInput
            className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-4"
            value={severity}
            onChangeText={setSeverity}
            placeholder="e.g. Mild, Moderate, Severe"
            placeholderTextColor="#94a3b8"
          />

          <Text className="text-sm font-semibold text-[#162623] mb-2">
            Additional Symptoms / Notes
          </Text>
          <TextInput
            className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-4 h-24"
            value={notes}
            onChangeText={setNotes}
            placeholder="Describe when the pain started, triggers, etc."
            placeholderTextColor="#94a3b8"
            multiline
          />
        </View>

        <TouchableOpacity
          className="bg-[#295255] py-4 rounded-2xl items-center shadow-sm"
          onPress={handleSavePainMap}
          disabled={submitting}
        >
          <Text className="text-white font-bold text-lg">
            Save & Submit Pain Map
          </Text>
        </TouchableOpacity>
      </View>
    </SafeAreaView>
  );
}
