from django import forms
from .models import Posting, Profile


class ProfileForm(forms.ModelForm):
    confirm = forms.BooleanField(label='I reviewed these skills and experience and confirm they are accurate.')

    class Meta:
        model = Profile
        fields = ['skills', 'experience', 'target_roles', 'preferred_location', 'remote']
        widgets = {'skills': forms.Textarea(attrs={'rows': 5}),
                   'experience': forms.Textarea(attrs={'rows': 8})}

    def clean_skills(self):
        value = self.cleaned_data['skills'].strip()
        if not value:
            raise forms.ValidationError('Enter at least one skill before confirming your profile.')
        if len(value) > 15000:
            raise forms.ValidationError('Limit skills to 15,000 characters.')
        return value

    def clean_experience(self):
        value = self.cleaned_data['experience'].strip()
        if len(value) > 25000:
            raise forms.ValidationError('Limit experience to 25,000 characters.')
        return value


class ResumeForm(forms.Form):
    file = forms.FileField(required=False, label='Résumé file',
                           help_text='PDF, DOCX, HTML, or TXT; maximum 20 MB. Scanned PDFs need pasted text.')
    text = forms.CharField(required=False, max_length=60000, label='Or paste résumé text',
                           widget=forms.Textarea(attrs={'rows': 6}))

    def clean(self):
        from pathlib import Path
        cleaned = super().clean()
        upload, text = cleaned.get('file'), cleaned.get('text')
        if bool(upload) == bool(text):
            raise forms.ValidationError('Choose either a résumé file or pasted text.')
        if upload:
            if upload.size > 20 * 1024 * 1024:
                self.add_error('file', 'Maximum file size is 20 MB.')
            if Path(upload.name).suffix.lower() not in {'.pdf', '.docx', '.html', '.htm', '.txt'}:
                self.add_error('file', 'Choose PDF, DOCX, HTML, or TXT.')
        return cleaned


STYLES = [('', 'Any arrangement'), ('remote', 'Remote'), ('onsite', 'On-site'), ('hybrid', 'Hybrid')]
TYPES = [('', 'Any type'), ('FULLTIME', 'Full-time'), ('PARTTIME', 'Part-time'),
         ('CONTRACTOR', 'Contract'), ('INTERN', 'Internship')]


class SearchForm(forms.Form):
    query = forms.CharField(max_length=300, label='Role or keywords',
                            widget=forms.TextInput(attrs={'placeholder': 'e.g. Python developer'}))
    location = forms.CharField(required=False, max_length=200,
                               widget=forms.TextInput(attrs={'placeholder': 'City or region'}))
    country = forms.RegexField(r'^[a-zA-Z]{2}$', initial='us', max_length=2, label='Country code',
                               widget=forms.TextInput(attrs={'list': 'countries', 'placeholder': 'us, ca, gb'}))
    date_posted = forms.ChoiceField(label='Posted within', initial='month', choices=[
        ('all', 'Any time'), ('today', 'Today'), ('3days', '3 days'), ('week', 'Week'), ('month', 'Month')])
    work_style = forms.ChoiceField(required=False, choices=STYLES)
    employment_type = forms.ChoiceField(required=False, choices=TYPES)

    def clean_country(self):
        return self.cleaned_data['country'].lower()


class FilterForm(forms.Form):
    role = forms.CharField(required=False, max_length=200, label='Job title')
    q = forms.CharField(required=False, max_length=300, label='Keywords',
                        widget=forms.TextInput(attrs={'placeholder': 'Python "machine learning"'}))
    location = forms.CharField(required=False, max_length=200)
    company = forms.CharField(required=False, max_length=200,
                              widget=forms.TextInput(attrs={'list': 'companies'}))
    age = forms.ChoiceField(required=False, label='Posted', choices=[
        ('', 'Any time'), ('1', 'Last 24 hours'), ('3', 'Last 3 days'), ('7', 'Last 7 days'),
        ('30', 'Last 30 days'), ('custom', 'Date range')])
    sort = forms.ChoiceField(required=False, choices=[('', 'Newest first'), ('score', 'Highest score'),
                                                    ('company', 'Company A–Z'), ('role', 'Title A–Z')])
    start = forms.DateField(required=False, label='Posted from', widget=forms.DateInput(attrs={'type': 'date'}))
    end = forms.DateField(required=False, label='Posted through', widget=forms.DateInput(attrs={'type': 'date'}))
    publisher = forms.ChoiceField(required=False, label='Source')
    work_style = forms.ChoiceField(required=False, choices=STYLES + [('unknown', 'Unknown')])
    employment_type = forms.ChoiceField(required=False, choices=TYPES)
    assessment = forms.ChoiceField(required=False, label='AI score', choices=[
        ('', 'Any status'), ('scored', 'Scored'), ('unscored', 'Unscored'), ('stale', 'Stale')])
    min_score = forms.IntegerField(required=False, min_value=0, max_value=100, label='Minimum score')
    saved = forms.ChoiceField(required=False, label='Application', choices=[('', 'Any status'),
        ('yes', 'Saved'), ('no', 'Unsaved')])
    run = forms.IntegerField(required=False, min_value=1, widget=forms.HiddenInput)
    scope = forms.ChoiceField(required=False, choices=[('', 'Latest'), ('all', 'All')], widget=forms.HiddenInput)
    show = forms.ChoiceField(required=False, choices=Posting.Disposition.choices, widget=forms.HiddenInput)

    def __init__(self, *args, publishers, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['publisher'].choices = [('', 'All publishers')] + [(x, x) for x in publishers]

    def clean(self):
        data = super().clean()
        if data.get('age') == 'custom':
            start, end = data.get('start'), data.get('end')
            if not start and not end:
                raise forms.ValidationError('Select a start or end date.')
            if start and end and start > end:
                raise forms.ValidationError('The start date must be on or before the end date.')
        return data


class ScoringForm(forms.Form):
    prompt = forms.CharField(max_length=12000, label='Scoring instructions',
                             widget=forms.Textarea(attrs={'rows': 11}))
    skills_weight = forms.IntegerField(min_value=0, max_value=100, label='Skills (%)')
    experience_weight = forms.IntegerField(min_value=0, max_value=100, label='Experience (%)')

    def clean_prompt(self):
        return self.cleaned_data['prompt'].replace('\r\n', '\n')

    def clean(self):
        data = super().clean()
        if 'skills_weight' in data and 'experience_weight' in data:
            if data['skills_weight'] + data['experience_weight'] != 100:
                raise forms.ValidationError('Skills and experience must total 100%.')
        return data
